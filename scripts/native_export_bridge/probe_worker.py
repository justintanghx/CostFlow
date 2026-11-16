import contextlib,os,sys
from pathlib import Path
root=Path(sys.argv[1]);sys.path.insert(0,str(root))
os.environ['QT_QPA_PLATFORM']='offscreen'
from preflight_protocol import read_probe,make_probe
binary=sys.stdout.buffer
binding=read_probe(sys.stdin.buffer)
with contextlib.redirect_stdout(sys.stderr):
    reply=make_probe(root,binding)
binary.write(reply);binary.flush()
# Exactly the preflight frame is consumed; a marker stands in for the FIRST TAR.
assert sys.stdin.buffer.read(4)==b'TAR!'
binary.write(b'OK!');binary.flush()
