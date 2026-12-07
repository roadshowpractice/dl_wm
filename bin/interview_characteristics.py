#!/usr/bin/env python3
"""interview_characteristics.py — audio-only speaker split + interview stats.

Uses the sound (not the transcript) to separate two voices:

  1. decode to 16 kHz mono;
  2. frame it (25 ms / 10 ms), MFCC + energy VAD;
  3. cluster the speech frames into 2 speakers (k-means, fixed seed);
  4. smooth the frame labels and build turns;
  5. report talk-time split, turn-taking, pauses, pitch/voice stats.

Optional --srt maps subtitle segments onto the discovered speakers, giving
words/min and question counts per speaker (an interviewer usually has the higher
question rate).

This is deliberately dependency-light: numpy + scipy + matplotlib + ffmpeg.
It assumes **two** voices and does not separate overlapping speech. It does not
name or identify anyone; it labels Speaker 1 / Speaker 2.

Usage:
  bin/interview_characteristics.py VIDEO [--srt FILE] [--out DIR]
  bin/interview_characteristics.py VIDEO --max-seconds 300   # quick sample
"""
import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
import wave
from collections import Counter
from pathlib import Path

import numpy as np
from scipy.cluster.vq import kmeans2
from scipy.fft import dct
from scipy.ndimage import median_filter

SR = 16000
FRAME = 400          # 25 ms
HOP = 160            # 10 ms
NFFT = 512
NMELS = 26
NCEP = 13
EPS = 1e-10


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def decode_audio(path, max_seconds=0, start=0):
    cmd = ["ffmpeg", "-v", "error"]
    if start:
        cmd += ["-ss", str(start)]
    if max_seconds:
        cmd += ["-t", str(max_seconds)]
    cmd += ["-i", str(path), "-vn", "-ac", "1", "-ar", str(SR),
            "-f", "s16le", "-acodec", "pcm_s16le", "-"]
    p = subprocess.run(cmd, capture_output=True)
    if p.returncode != 0:
        sys.exit("ffmpeg failed:\n" + p.stderr.decode(errors="replace")[-1000:])
    x = np.frombuffer(p.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    if x.size == 0:
        sys.exit("no audio decoded")
    return x


def mel_filterbank():
    def hz2mel(f):
        return 2595.0 * math.log10(1.0 + f / 700.0)

    def mel2hz(m):
        return 700.0 * (10.0 ** (m / 2595.0) - 1.0)

    mels = np.linspace(hz2mel(0), hz2mel(SR / 2), NMELS + 2)
    bins = np.floor((NFFT + 1) * mel2hz(mels) / SR).astype(int)
    fb = np.zeros((NMELS, NFFT // 2 + 1), dtype=np.float32)
    for i in range(1, NMELS + 1):
        l, c, r = bins[i - 1], bins[i], bins[i + 1]
        if c > l:
            fb[i - 1, l:c] = (np.arange(l, c) - l) / (c - l)
        if r > c:
            fb[i - 1, c:r] = (r - np.arange(c, r)) / (r - c)
    return fb


def frame_features(x, fb):
    if len(x) < FRAME:
        x = np.pad(x, (0, FRAME - len(x)))
    x = np.append(x[0], x[1:] - 0.97 * x[:-1]).astype(np.float32)
    frames = np.lib.stride_tricks.sliding_window_view(x, FRAME)[::HOP]
    n = len(frames)
    win = np.hamming(FRAME).astype(np.float32)
    freqs = np.fft.rfftfreq(NFFT, 1.0 / SR).astype(np.float32)
    mfcc = np.empty((n, NCEP), dtype=np.float32)
    rms = np.empty(n, dtype=np.float32)
    centroid = np.empty(n, dtype=np.float32)
    step = 20000
    for s in range(0, n, step):
        f = frames[s:s + step].astype(np.float32) * win
        rms[s:s + step] = np.sqrt(np.mean(f ** 2, axis=1) + EPS)
        spec = np.abs(np.fft.rfft(f, NFFT)) ** 2
        centroid[s:s + step] = ((spec @ freqs) / (np.sum(spec, axis=1) + EPS)).astype(np.float32)
        mel = spec @ fb.T
        mfcc[s:s + step] = dct(np.log(mel + 1e-8), type=2, axis=1, norm="ortho")[:, :NCEP]
    return mfcc, rms, centroid, n


def pitch_stats(frames, idx, sr=SR):
    """Median F0 over sampled frames (autocorrelation, 80-400 Hz)."""
    if len(idx) == 0:
        return None
    idx = idx[:3000]
    f = frames[idx].astype(np.float32)
    f = f - f.mean(axis=1, keepdims=True)
    f = f * np.hamming(FRAME).astype(np.float32)
    spec = np.fft.rfft(f, 1024)
    ac = np.fft.irfft(spec * np.conj(spec), 1024)[:, :201]
    ac = ac / (ac[:, :1] + EPS)
    min_lag, max_lag = int(sr / 400), int(sr / 80)
    seg = ac[:, min_lag:max_lag + 1]
    lag = np.argmax(seg, axis=1) + min_lag
    strength = seg[np.arange(len(seg)), lag - min_lag]
    ok = strength > 0.3
    if not np.any(ok):
        return None
    f0 = sr / lag[ok]
    return {"median_hz": round(float(np.median(f0)), 1),
            "p10_hz": round(float(np.percentile(f0, 10)), 1),
            "p90_hz": round(float(np.percentile(f0, 90)), 1),
            "voiced_frames": int(np.sum(ok))}


def smooth_labels(labels, smooth_s):
    n = len(labels)
    if n == 0:
        return labels
    filled = labels.copy()
    good = np.where(labels >= 0)[0]
    if len(good) == 0:
        return labels
    filled = np.interp(np.arange(n), good, labels[good]).round().astype(int)
    size = max(1, int(round(smooth_s * SR / HOP)))
    if size % 2 == 0:
        size += 1
    sm = median_filter(filled, size=size, mode="nearest")
    sm[labels < 0] = -1
    return sm


def runs(labels):
    out = []
    n = len(labels)
    i = 0
    while i < n:
        j = i + 1
        while j < n and labels[j] == labels[i]:
            j += 1
        out.append((i, j, int(labels[i])))
        i = j
    return out


def segments_from_labels(labels, merge_gap_s=0.35):
    raw = []
    for a, b, lab in runs(labels):
        if lab < 0:
            continue
        raw.append([a * HOP / SR, b * HOP / SR, lab])
    merged = []
    for s in raw:
        if merged and merged[-1][2] == s[2] and s[0] - merged[-1][1] <= merge_gap_s:
            merged[-1][1] = s[1]
        else:
            merged.append(s)
    return merged


def parse_srt(path):
    ts = re.compile(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})")
    def sec(g):
        return int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2]) + int(g[3]) / 1000.0
    rows, cur = [], None
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        m = ts.search(line)
        if m:
            if cur:
                rows.append(cur)
            g = m.groups()
            cur = {"start": sec(g[:4]), "end": sec(g[4:]), "text": []}
        elif cur is not None:
            if line.strip():
                cur["text"].append(re.sub(r"<[^>]+>", "", line.strip()))
            elif cur["text"]:
                rows.append(cur)
                cur = None
    if cur:
        rows.append(cur)
    for r in rows:
        r["text"] = " ".join(r["text"]).strip()
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description="Audio-only 2-speaker interview characteristics")
    ap.add_argument("media")
    ap.add_argument("--srt", help="optional SRT to map text per speaker")
    ap.add_argument("--out", help="output directory")
    ap.add_argument("--max-seconds", type=float, default=0, help="analyse only N seconds")
    ap.add_argument("--start", type=float, default=0, help="start offset in seconds")
    ap.add_argument("--speakers", type=int, default=2)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--smooth", type=float, default=2.0, help="label smoothing seconds")
    ap.add_argument("--min-turn", type=float, default=1.5, help="drop turns shorter than this")
    ap.add_argument("--no-plot", action="store_true")
    a = ap.parse_args(argv)

    media = Path(a.media)
    if not media.exists():
        sys.exit(f"not found: {media}")
    out = Path(a.out) if a.out else media.parent / (media.stem + "_interview")
    out.mkdir(parents=True, exist_ok=True)

    x = decode_audio(media, a.max_seconds, a.start)
    fb = mel_filterbank()
    mfcc, rms, centroid, n = frame_features(x, fb)

    noise = float(np.percentile(rms, 20))
    peak = float(np.percentile(rms, 95))
    thr = max(noise * 1.5, peak * 0.08)
    speech = rms > thr
    if np.sum(speech) < 100:
        sys.exit("not enough speech frames after VAD")

    # speaker features over ~1 s windows: mean MFCC + centroid + RMS + F0.
    # Frame-level MFCCs follow phonemes more than voices, so window statistics
    # are what actually separate the two speakers.
    frame_view = np.lib.stride_tricks.sliding_window_view(
        np.append(x[0], x[1:] - 0.97 * x[:-1]).astype(np.float32), FRAME)[::HOP]
    k = max(2, a.speakers)
    win_frames = max(10, int(round(1.0 * SR / HOP)))
    nwin = (n + win_frames - 1) // win_frames
    feats, win_ids = [], []
    for wi in range(nwin):
        lo, hi = wi * win_frames, min(n, (wi + 1) * win_frames)
        sp = np.where(speech[lo:hi])[0] + lo
        if len(sp) < max(8, int(0.15 * (hi - lo))):
            continue
        mf = mfcc[sp].mean(axis=0)
        centw = float(np.median(centroid[sp]))
        rmsw = float(np.mean(rms[sp]))
        sub = sp[::max(1, len(sp) // 15)][:15]
        f0 = float((pitch_stats(frame_view, sub) or {}).get("median_hz") or 0.0)
        feats.append(np.concatenate([mf, [centw, rmsw, f0]]))
        win_ids.append(wi)
    if len(feats) < k:
        sys.exit("not enough speech windows to cluster")
    feats = np.vstack(feats)
    mu, sd = feats.mean(axis=0), feats.std(axis=0) + 1e-6
    z = (feats - mu) / sd
    k = max(2, a.speakers)
    best = None
    for attempt in range(4):
        cent, wlab = kmeans2(z, k, minit="++", seed=a.seed + attempt, iter=100)
        counts = np.bincount(wlab, minlength=k)
        if np.all(counts > max(3, 0.03 * len(wlab))):
            best = (cent, wlab)
            break
    if best is None:
        cent, wlab = kmeans2(z, k, minit="++", seed=a.seed, iter=100)
        best = (cent, wlab)
    cent, wlab = best
    labels = np.full(n, -1, dtype=int)
    for wi, lab in zip(win_ids, wlab):
        lo, hi = wi * win_frames, min(n, (wi + 1) * win_frames)
        idx = np.arange(lo, hi)[speech[lo:hi]]
        labels[idx] = int(lab)
    labels = smooth_labels(labels, a.smooth)

    # separation between cluster centroids, relative to spread
    sep = float(np.linalg.norm(cent[0] - cent[1]) / (np.mean(np.std(z, axis=0)) + EPS)) if k == 2 else None

    segs = segments_from_labels(labels)
    segs = [s for s in segs if s[1] - s[0] >= a.min_turn]
    speech_dur = float(np.sum(speech) * HOP / SR)
    labelled_dur = float(np.sum(labels >= 0) * HOP / SR)
    total_dur = len(x) / SR

    idx_by_spk = {i: np.where(labels == i)[0] for i in range(k)}
    speakers = []
    for i in range(k):
        ss = [s for s in segs if s[2] == i]
        talk = float(np.sum(labels == i)) * HOP / SR
        turns = len(ss)
        lens = [s[1] - s[0] for s in ss]
        cent_i = float(np.median(centroid[idx_by_spk[i]])) if len(idx_by_spk[i]) else None
        spk = {
            "speaker": i + 1,
            "talk_s": round(talk, 2),
            "share_of_speech": round(talk / labelled_dur, 4) if labelled_dur else 0,
            "turns": turns,
            "mean_turn_s": round(float(np.mean(lens)), 2) if lens else 0,
            "median_turn_s": round(float(np.median(lens)), 2) if lens else 0,
            "longest_turn_s": round(float(np.max(lens)), 2) if lens else 0,
            "first_turn_s": round(ss[0][0], 2) if ss else None,
            "last_turn_s": round(ss[-1][1], 2) if ss else None,
            "spectral_centroid_hz": round(cent_i, 1) if cent_i else None,
            "pitch": pitch_stats(frame_view, idx_by_spk[i]),
        }
        speakers.append(spk)

    pauses = []
    for prev, nxt in zip(segs, segs[1:]):
        g = nxt[0] - prev[1]
        if g > 0.5:
            pauses.append(g)
    summary = {
        "input": str(media),
        "input_sha256": sha256_file(media),
        "analysed_seconds": round(total_dur, 2),
        "speech_seconds": round(speech_dur, 2),
        "start_seconds": a.start,
        "speech_fraction": round(speech_dur / total_dur, 4) if total_dur else 0,
        "labelled_seconds": round(labelled_dur, 2),
        "speakers_assumed": k,
        "cluster_separation": round(sep, 3) if sep is not None else None,
        "turns": len(segs),
        "switch_rate_per_min": round((max(0, len(segs) - 1)) / (total_dur / 60), 2) if total_dur else 0,
        "pauses_gt_0.5s": len(pauses),
        "pause_total_s": round(sum(pauses), 2),
        "pause_median_s": round(float(np.median(pauses)), 2) if pauses else 0,
        "pause_longest_s": round(float(np.max(pauses)), 2) if pauses else 0,
        "speakers": speakers,
        "method": "per-second window features (mean 13 MFCCs, spectral centroid, RMS, F0); energy VAD; k-means (2); median smoothing",
        "quality": ("weak separation; treat labels with caution" if (sep is not None and sep < 1.5) else "usable separation"),
        "seed": a.seed,
        "limitations": "assumes 2 voices; no overlapping-speech separation; no identity names",
    }

    srt_rows = []
    if a.srt:
        for r in parse_srt(a.srt):
            s0, s1 = int(r["start"] * SR / HOP), int(r["end"] * SR / HOP)
            labs = labels[max(0, s0):max(0, s1)]
            labs = labs[labs >= 0]
            if len(labs):
                spk = int(np.bincount(labs, minlength=k).argmax())
                conf = float(np.mean(labs == spk))
            else:
                spk, conf = None, 0.0
            words = len(re.findall(r"[A-Za-z0-9']+", r["text"]))
            srt_rows.append({"start": round(r["start"], 2), "end": round(r["end"], 2),
                             "speaker": (spk + 1) if spk is not None else "",
                             "confidence": round(conf, 3), "words": words,
                             "questions": r["text"].count("?"), "text": r["text"]})
        for i in range(k):
            rows_i = [r for r in srt_rows if r["speaker"] == i + 1]
            words = sum(r["words"] for r in rows_i)
            qs = sum(r["questions"] for r in rows_i)
            talk_min = speakers[i]["talk_s"] / 60 if speakers[i]["talk_s"] else 0
            speakers[i]["words"] = words
            speakers[i]["words_per_min"] = round(words / talk_min, 1) if talk_min else 0
            speakers[i]["questions"] = qs
            speakers[i]["question_rate_per_min"] = round(qs / talk_min, 2) if talk_min else 0
        summary["srt"] = str(a.srt)
        summary["srt_segments"] = len(srt_rows)

    (out / "speakers.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    with open(out / "segments.tsv", "w", encoding="utf-8") as fh:
        fh.write("start_s\tend_s\tduration_s\tspeaker\n")
        for s in segs:
            fh.write(f"{s[0]:.2f}\t{s[1]:.2f}\t{s[1]-s[0]:.2f}\tSpeaker {s[2]+1}\n")
    if srt_rows:
        with open(out / "segments_text.tsv", "w", encoding="utf-8") as fh:
            fh.write("start_s\tend_s\tspeaker\tconfidence\twords\tquestions\ttext\n")
            for r in srt_rows:
                fh.write(f"{r['start']}\t{r['end']}\t{r['speaker']}\t{r['confidence']}\t"
                         f"{r['words']}\t{r['questions']}\t{r['text']}\n")

    lines = ["# Interview characteristics (audio speaker split)", "",
             f"- input: `{media}`",
             f"- analysed: {summary['analysed_seconds']} s; speech {summary['speech_seconds']} s "
             f"({summary['speech_fraction']*100:.1f}%)",
             f"- speakers assumed: {k}; cluster separation: {summary['cluster_separation']} "
             f"({summary['quality']})",
             f"- turns: {summary['turns']}; switches/min: {summary['switch_rate_per_min']}",
             f"- pauses >0.5 s: {summary['pauses_gt_0.5s']} "
             f"(total {summary['pause_total_s']} s, longest {summary['pause_longest_s']} s)",
             "", "| speaker | talk | share | turns | median turn | longest | median Hz | words/min | ?/min |",
             "|---|---|---|---|---|---|---|---|---|"]
    for s in speakers:
        lines.append(f"| Speaker {s['speaker']} | {s['talk_s']} s | {s['share_of_speech']*100:.1f}% | "
                     f"{s['turns']} | {s['median_turn_s']} s | {s['longest_turn_s']} s | "
                     f"{(s.get('pitch') or {}).get('median_hz','')} | {s.get('words_per_min','')} | "
                     f"{s.get('question_rate_per_min','')} |")
    lines += ["", "## Method", "",
              "Energy VAD + per-second window features (mean MFCC, centroid, RMS, F0), k-means (2), median smoothing. "
              "Labels are Speaker 1/2, not names. Overlapping speech is not separated.",
              "", "## Limits", "",
              "- Assumes exactly two voices.",
              "- No speaker identification or names.",
              "- Music, laughter and overlapping talk can confuse the frame labels.",
              "- Pitch is a sampled autocorrelation estimate, not a forensic measurement.", ""]
    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")

    if not a.no_plot:
        try:
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
            fig, ax = plt.subplots(figsize=(11, 2.8))
            colors = {0: "#1f77b4", 1: "#d62728"}
            for s in segs:
                ax.axvspan(s[0] / 60, s[1] / 60, ymin=0.15 + 0.35 * s[2],
                           ymax=0.5 + 0.35 * s[2], color=colors.get(s[2], "gray"), linewidth=0)
            ax.set_xlabel("minutes")
            ax.set_yticks([0.3, 0.7])
            ax.set_yticklabels([f"Speaker 1 ({speakers[0]['share_of_speech']*100:.0f}%)",
                                f"Speaker 2 ({speakers[1]['share_of_speech']*100:.0f}%)"
                                ] if len(speakers) > 1 else ["Speaker 1"])
            ax.set_title("Interview speaker timeline (key: colour = speaker; width = talk time)")
            ax.grid(axis="x", alpha=0.2)
            fig.tight_layout()
            fig.savefig(out / "speaker_timeline.png", dpi=120)
            plt.close(fig)
        except Exception as exc:  # noqa: BLE001
            (out / "plot_error.txt").write_text(str(exc), encoding="utf-8")

    # short voice samples for human verification
    try:
        for i in range(k):
            ss = [s for s in segs if s[2] == i and s[1] - s[0] >= 3]
            if not ss:
                continue
            s = ss[len(ss) // 2]
            start = int(s[0] * SR)
            clip = x[start:start + min(8 * SR, int((s[1] - s[0]) * SR))]
            pcm = (np.clip(clip, -1, 1) * 32767).astype(np.int16)
            with wave.open(str(out / f"speaker{i+1}_sample.wav"), "wb") as wf:
                wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(SR)
                wf.writeframes(pcm.tobytes())
    except Exception:  # noqa: BLE001
        pass

    files = sorted(p for p in out.iterdir() if p.is_file() and p.name != "SHA256SUMS")
    with open(out / "SHA256SUMS", "w", encoding="utf-8") as fh:
        for p in files:
            fh.write(f"{sha256_file(p)}  {p.name}\n")

    print(json.dumps({"out": str(out), "speech_s": summary["speech_seconds"],
                      "turns": summary["turns"], "separation": summary["cluster_separation"],
                      "speakers": [{k2: s.get(k2) for k2 in
                                    ("speaker", "share_of_speech", "turns", "median_turn_s")}
                                   for s in speakers]}, indent=1))


if __name__ == "__main__":
    main()
