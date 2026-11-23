"""Read one preflight frame before accepting the first archive marker."""
import contextlib
import os
import sys
from pathlib import Path


def main():
    root = Path(sys.argv[1])
    sys.path.insert(0, str(root))
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from preflight_protocol import make_probe, read_probe

    binary = sys.stdout.buffer
    binding = read_probe(sys.stdin.buffer)
    with contextlib.redirect_stdout(sys.stderr):
        reply = make_probe(root, binding)
    binary.write(reply)
    binary.flush()
    # Only the preflight frame has been consumed at this point.
    assert sys.stdin.buffer.read(4) == b"TAR!"
    binary.write(b"OK!")
    binary.flush()


if __name__ == "__main__":
    main()
