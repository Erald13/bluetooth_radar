"""Root entry point required by python-for-android / buildozer.

p4a looks for main.py at the top of `source.dir`. The real application
lives in the `src` package, so this file just forwards to it.
"""
from src.main import main

if __name__ == "__main__":
    main()
