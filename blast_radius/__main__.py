"""Makes 'python -m blast_radius ...' work: Python runs this file for 'python -m <package>'."""

from .cli import main  # the real entry point lives in cli.py

main()  # read the command line and run the chosen command
