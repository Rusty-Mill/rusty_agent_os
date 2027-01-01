"""Rebuild damaged RUN1 executable banks into a NEW offline disposable image."""
import argparse
import json
import os
from pathlib import Path
import tempfile

from package import SIZE, SLOT, bounded, inspect, require
from runtime import hold_volume


def recover(source, donor, destination):
    for path in (source, donor):
        require(not path.is_symlink() and path.is_file() and path.stat().st_size == SIZE,
                'expected regular RUN1 disk')
    require(not source.samefile(donor), 'distinct donor required')
    require(not os.path.lexists(destination), 'destination exists')
    with hold_volume(source), hold_volume(donor):
        damaged = bounded(source, SIZE)
        trusted = bounded(donor, SIZE)
        inspect(trusted)
        require(len(damaged) == SIZE and damaged[:512] == trusted[:512] and
                damaged[22*512:24*512] == trusted[22*512:24*512], 'catalog mismatch')
        result = bytearray(damaged)
        replaced = []
        for index, app in enumerate((41, 83, 96, 97)):
            changed = False
            for bank in (32, 128):
                start = (bank + index*24)*512
                slot = slice(start, start+SLOT)
                if damaged[slot] != trusted[slot]:
                    result[slot] = trusted[slot]
                    changed = True
            if changed:
                replaced.append(app)
        require(replaced, 'no executable changes')
        inspect(result)
        # Never rename over an existing name, even if it appeared mid-copy.
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix='.rescue-') as stage:
            stage.write(result)
            stage.flush()
            os.fsync(stage.fileno())
            stage.seek(0)
            require(stage.read() == result, 'staging verification failed')
            require(bounded(source, SIZE) == damaged and bounded(donor, SIZE) == trusted,
                    'input changed')
            os.link(stage.name, destination)
        directory = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return dict(replaced=replaced, status='staged for guest validation')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('damaged', type=Path)
    parser.add_argument('trusted', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    print(json.dumps(recover(args.damaged, args.trusted, args.output)))
