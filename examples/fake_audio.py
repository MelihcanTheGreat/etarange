"""Pretend to process audio files, reporting progress in various ways.

usage: python fake_audio.py [FILES] [SECONDS_PER_FILE] [--style STYLE] [--crash-at N] [--ask-at N] [--slow-start]

styles: report   etarange's own line format
        count    ordinary log lines such as "[3/10] ses_03.wav"
        percent  "%30 tamamlandı"
        tqdm     a redrawn progress bar (needs tqdm)
        unknown  no total
"""

import argparse
import sys
import time

parser = argparse.ArgumentParser()
parser.add_argument("files", nargs="?", type=int, default=10)
parser.add_argument("seconds", nargs="?", type=float, default=3)
parser.add_argument("--style", choices=["report", "count", "percent", "tqdm", "unknown"], default="report")
parser.add_argument("--crash-at", type=int)
parser.add_argument("--ask-at", type=int, help="pretend to wait for an approval before this file")
parser.add_argument("--ask-seconds", type=float, default=10)
parser.add_argument("--slow-start", action="store_true", help="load a model first, then speed up gradually")
args = parser.parse_args()

if args.slow_start:
    print("loading model")
    time.sleep(3 * args.seconds)

bar = None
if args.style == "tqdm":
    from tqdm import tqdm

    bar = tqdm(total=args.files, desc="ses", file=sys.stdout)

for number in range(1, args.files + 1):
    name = f"ses_{number:02d}.wav"
    if args.style == "report":
        print(f"::etarange:: {number - 1}/{args.files} processing {name}")
    if number == args.ask_at:
        print(f"::etarange:: waiting Is {name} good enough to continue?")
        time.sleep(args.ask_seconds)
        print("::etarange:: resumed")
    if number == args.crash_at:
        raise RuntimeError(f"cannot decode {name}")
    time.sleep(args.seconds * (1 + 1.5 / number**2 if args.slow_start else 1))
    if bar:
        bar.update(1)
    elif args.style == "count":
        print(f"[{number}/{args.files}] {name}")
    elif args.style == "percent":
        print(f"%{100 * number // args.files} tamamlandı")
    elif args.style == "unknown":
        print(f"::etarange:: {number} {name}")
    else:
        print(f"finished {name}")
if bar:
    bar.close()
if args.style == "report":
    print(f"::etarange:: {args.files}/{args.files} all files ready")
