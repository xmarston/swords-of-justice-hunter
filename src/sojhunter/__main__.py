"""Entry point: `python -m sojhunter`, and the portable .exe."""

import multiprocessing

from sojhunter.app.main import main

if __name__ == "__main__":
    multiprocessing.freeze_support()     # the sparkle search runs in worker processes
    main()
