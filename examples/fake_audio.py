"""Pretend to process audio files, reporting progress in etarange's line format.

usage: python fake_audio.py [FILES] [SECONDS_PER_FILE] [--crash-at N]
"""

import argparse
import time

parser = argparse.ArgumentParser()
parser.add_argument("files", nargs="?", type=int, default=10)
parser.add_argument("seconds", nargs="?", type=float, default=3)
parser.add_argument("--crash-at", type=int)
args = parser.parse_args()

for number in range(1, args.files + 1):
    name = f"ses_{number:02d}.wav"
    print(f"::etarange:: {number - 1}/{args.files} processing {name}")
    if number == args.crash_at:
        raise RuntimeError(f"cannot decode {name}")
    time.sleep(args.seconds)
    print(f"finished {name}")
print(f"::etarange:: {args.files}/{args.files} all files ready")
