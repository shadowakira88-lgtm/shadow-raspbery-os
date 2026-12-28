import signal
import sys
import threading

from . import config, downloads, files, net, peers, screen, server, sources, system

signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
config.load()
server.start_api()
net.start()
threading.Thread(target=peers.watch, daemon=True).start()
sources.start()
downloads.start()
screen.start()
system.start()
files.trim_thumbs()
print(f"Shadow Explorer 1.0.{config.version()} is ready on port {config.cfg['port']}", flush=True)
server.start_ui()
