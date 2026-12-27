#!/usr/bin/env python3
"""Audit of everything Claude Code loads before you type. The work is in audit.py.

  python3 map.py                 measure, write the page, print the report
  python3 map.py --read [PART]   print the memory files with line numbers
  python3 map.py --off X [X...]  turn off number X of the last report, or skill:NAME server:NAME
                                 plugin:NAME agent:NAME (can be undone)
  python3 map.py --on X [X...]   turn it on again
  python3 map.py --backup FILE   copy a memory file before it is edited

Reads only this computer, sends nothing. Needs Python 3.7 or newer and nothing else."""
import os, sys

if __name__ == '__main__':
    if sys.version_info < (3, 7):
        sys.exit('NO PYTHON: this Python is too old (%d.%d), the map needs 3.7 or newer. Use the way without Python.' % sys.version_info[:2])
    sys.dont_write_bytecode = True      # leave no extra files in the skill folder
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    try:
        import audit
        audit.main()
    except KeyboardInterrupt:
        sys.exit('Stopped. Nothing was changed.')
    except Exception as e:      # a stranger should read one sentence, not a traceback
        sys.exit('MAP FAILED: %s: %s. Use the way without Python.' % (type(e).__name__, e))
