"""Adapter for existing host APIs; inputs contain no expected values.

The parent checks actual command bytes and journal files. This child does not
decide whether the answer is right and cannot replace the parent's oracle.
"""
import json
from pathlib import Path
import sys


def main():
    host = Path(sys.argv[1]).resolve()
    sys.path.insert(0, str(host))
    from capture_protocol import Command
    from capture_client import Journal
    request = json.loads(sys.stdin.read())
    wires = [Command(**row).wire.hex() for row in request['commands']]
    path = Path(request['journal'])
    journal = Journal(path)
    for value in request['entries']:
        journal.append('boundary_sample', value=value)
    reopened = Journal(path)
    bad = path.with_name('bad-journal.jsonl')
    bad.write_text('{"seq":2,"kind":"boundary_sample"}\n')
    try:
        Journal(bad)
    except ValueError:
        rejected = True
    else:
        rejected = False
    print(json.dumps({'wires': wires, 'restored': reopened.events,
                      'malformed_sequence_rejected': rejected}))


if __name__ == '__main__':
    main()
