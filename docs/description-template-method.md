# Method — Template, Credit Ring, Cross-Platform Migration
For Mimesis inclusion (Justin direction, Dec 14, 2026). Data: Dec 13, 2026
yt_channel_meta.py capture, 119 videos, hashes in LDC repo.

## 2. Template detection
Take every Short's full description text from videos.jsonl. Normalize
(lowercase, collapse whitespace). Extract heading lines. Count exact
heading strings across the corpus. Result: "ABOUT THIS CHANNEL" +
"WHAT LDC EXPLAINS IN THIS CLIP / KEY POINTS" appear together in 37/101
descriptions; 34 of those dated Dec 8. Median description 1,659 chars.
A human writing 37 descriptions does not repeat identical section
headings; a generator with a fixed scaffold does.

## 3. Credit ring
Parse credited sources from descriptions (source-attribution lines).
Count per source across 101 Shorts: Digital Social Hour 21, Thomas
Davenport 13, Shawn Johnson 11, Joey Jux 8, Stefan Molyneux 5,
Jake Shields 2, Shaun Attwood 1. Concentration is the signal: top-4
sources cover 53/101 clips.

## 4. Cross-platform migration
Compare the YouTube credit ring against the Instagram other-30 roster
from the Dec 12 reversescrape (146 posts, 32 points). Same names recur
(Davenport, Shawn Johnson, Joey Jux) at the top of both. Template
headings on YouTube match the templated-caption pattern on Instagram.
Conclusion carried: same production ring, new platform, fingerprints intact.
Caveat kept: release-time batching is possible on YouTube; the conjunction
of cadence + template + ring + migration is the evidence, not any one leg.

## Correction (Justin, Dec 14, 2026): do NOT lowercase
Case is evidence. The shouting is a marker: 53/101 titles carry a 4+-letter
ALL-CAPS word; description headings are ALL-CAPS. Normalization = whitespace
collapse only; case preserved and counted as its own signal (caps ratio per
title/description). Robots don't know how loud they are.
