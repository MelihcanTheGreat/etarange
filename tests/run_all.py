"""Run the test files side by side and report progress, so it can be watched with etarange.

usage: etarange run --name tests -- python tests/run_all.py [PYTHON ...]
"""

import re
import subprocess
import sys
import threading
from pathlib import Path

TESTS = Path(__file__).parent
FINISHED = re.compile(r"^(\S+::.*?) (PASSED|FAILED|ERROR|SKIPPED)")
LIFE = "survives or session or lost"  # the slowest file is split in two


def groups():
    for file in sorted(TESTS.glob("test_*.py")):
        if file.name == "test_jobs.py":
            yield [file, "-k", LIFE]
            yield [file, "-k", f"not ({LIFE})"]
        else:
            yield [file]


def pytest(python, *args):
    command = [python, "-m", "pytest", "-p", "no:cacheprovider", *map(str, args)]
    return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")


def main():
    pythons = sys.argv[1:] or [sys.executable]
    listing = pytest(pythons[0], TESTS, "--collect-only", "-q").communicate()[0]
    total = len(pythons) * sum("::" in line for line in listing.splitlines())
    print(f"::etarange:: 0/{total} starting", flush=True)
    done, failed, lock = 0, [], threading.Lock()

    def follow(process):
        nonlocal done
        lines = []
        for line in process.stdout:
            lines.append(line)
            if match := FINISHED.match(line):
                with lock:
                    done += 1
                    name = match[1].split("::")[-1].split("[")[0]
                    print(f"::etarange:: {done}/{total} {name}", flush=True)
        if process.wait():
            failed.append("".join(lines))

    threads = [threading.Thread(target=follow, args=[pytest(p, *g, "-v", "--tb=short")]) for p in pythons for g in groups()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    for output in failed:
        print(output[-6000:])
    print(f"{done} of {total} tests finished, {len(failed)} groups with failures", flush=True)
    return 1 if failed or done != total else 0


if __name__ == "__main__":
    sys.exit(main())
