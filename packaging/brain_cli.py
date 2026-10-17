"""Entry point of brain.exe, the console program editors launch (`brain mcp`, `brain hook ...`) and users can run."""
import sys

from brain.cli import main

if __name__ == "__main__":
    sys.exit(main())
