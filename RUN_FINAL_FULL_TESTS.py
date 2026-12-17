"""Run the full FIS FINAL Shadow regression suite."""
import subprocess, sys
if __name__ == "__main__":
    raise SystemExit(subprocess.call([sys.executable, "-m", "pytest", "-q"]))
