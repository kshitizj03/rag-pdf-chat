"""`python -m app` starts the worker.

Not `python -m app.worker`: multiprocessing imports the parent's main module again in the PDF child,
which would cost it 45 MB of its memory limit, unless that module's name ends in `.__main__`.
"""

import asyncio

from app.worker import main

if __name__ == "__main__":
    asyncio.run(main())
