"""Install the nightly job on a Mac, using launchd (macOS's built-in scheduler).

    python pipeline/schedule.py install              # every night at 03:30
    python pipeline/schedule.py install --at 07:00
    python pipeline/schedule.py status
    python pipeline/schedule.py uninstall

Run it with the same Python (virtual environment) you use for ingest.py: the job remembers it.

Why launchd and not cron: if the Mac is asleep at 03:30, cron skips that night, while launchd
runs the job when the Mac wakes up. RunAtLoad covers the other case, a Mac that was switched
off, by also starting the job at login. nightly.py's --max-age-hours stops that from
repeating work that was done a few hours ago.

On a Linux server you would skip this file; one cron line running nightly.py does the same.
"""
import argparse
import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path

LABEL = "local.ocean-map.nightly"
ROOT = Path(__file__).resolve().parent.parent
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOG = ROOT / "logs" / "nightly.log"


def parse_time(text):
    try:
        t = time.strptime(text, "%H:%M")
    except ValueError:
        raise argparse.ArgumentTypeError("use 24-hour HH:MM, e.g. 03:30")
    return t.tm_hour, t.tm_min


def job(hour, minute):
    """The launchd job description, as a dict."""
    d = {
        "Label": LABEL,
        # caffeinate -i keeps an idle Mac from falling asleep halfway through a download.
        # sys.executable is this virtual environment's Python; launchd doesn't activate one.
        "ProgramArguments": ["/usr/bin/caffeinate", "-i", sys.executable, "-u",
                             str(ROOT / "pipeline" / "nightly.py"), "--notify", "--max-age-hours", "12"],
        "WorkingDirectory": str(ROOT),
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "RunAtLoad": True,
        "StandardOutPath": str(LOG),
        "StandardErrorPath": str(LOG),
    }
    if "DATABASE_URL" in os.environ:   # launchd jobs don't see your shell's variables
        d["EnvironmentVariables"] = {"DATABASE_URL": os.environ["DATABASE_URL"]}
    return d


def launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def install(hour, minute):
    LOG.parent.mkdir(exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_bytes(plistlib.dumps(job(hour, minute)))
    PLIST.chmod(0o600)   # it may hold a DATABASE_URL
    domain = f"gui/{os.getuid()}"
    launchctl("bootout", f"{domain}/{LABEL}")   # replace an earlier install, if any
    for _ in range(5):   # bootout finishes in the background, so the first try can be too early
        result = launchctl("bootstrap", domain, str(PLIST))
        if result.returncode == 0:
            break
        time.sleep(1)
    else:
        sys.exit(f"launchctl refused the job: {result.stderr.strip()}")
    print(f"Installed: runs every night at {hour:02}:{minute:02}, and once now.")
    print(f"Watch it:  tail -f {LOG}")


def uninstall():
    launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    PLIST.unlink(missing_ok=True)
    print("Uninstalled. Your data and logs are untouched.")


def status():
    result = launchctl("print", f"gui/{os.getuid()}/{LABEL}")
    if result.returncode != 0:
        print("Schedule: not installed (python pipeline/schedule.py install)\n")
    else:
        keep = ("state =", "runs =", "last exit code =")
        lines = [ln.strip() for ln in result.stdout.splitlines() if ln.strip().startswith(keep)]
        print("Schedule: installed;", ", ".join(dict.fromkeys(lines)), "\n")
    import status as data_status
    data_status.main()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    add = sub.add_parser("install", help="run nightly.py every night")
    add.add_argument("--at", type=parse_time, default=(3, 30), metavar="HH:MM", help="local time (default 03:30)")
    sub.add_parser("status", help="is it installed, and when did each variable last refresh?")
    sub.add_parser("uninstall", help="remove the schedule")
    args = p.parse_args(argv)
    if sys.platform != "darwin":
        sys.exit("This installer is for macOS. On Linux, add a cron line that runs pipeline/nightly.py.")
    if args.command == "install":
        install(*args.at)
    elif args.command == "status":
        status()
    else:
        uninstall()


if __name__ == "__main__":
    main()
