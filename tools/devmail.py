"""
A mail catcher for development: a tiny SMTP server on this computer that accepts every email and keeps it as a file
instead of sending it. Point the portal's Email server at it (server 127.0.0.1, port 2525, security None, no user name)
to see password reset links, invitations and alert emails without a real mail account.

    python tools/devmail.py [--port 2525] [--folder .dev/mail]

Each email is saved as <time>-<n>.eml in the folder (open it with any mail program or a text editor) and its subject,
recipients and links are printed. Listens on 127.0.0.1 only. Standard library only.
"""
import argparse
import os
import re
import socketserver
import threading
import time
from email import message_from_bytes, policy

_count = 0
_lock = threading.Lock()


class _Handler(socketserver.StreamRequestHandler):
    folder = '.'

    def _say(self, line):
        self.wfile.write(line.encode() + b'\r\n')

    def handle(self):
        self._say('220 devmail ready')
        rcpts = []
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            cmd = raw.decode('utf-8', 'replace').strip()
            verb = cmd[:4].upper()
            if verb == 'EHLO':
                self._say('250-devmail')
                self._say('250-AUTH PLAIN LOGIN')
                self._say('250 SIZE 52428800')
            elif verb == 'HELO':
                self._say('250 devmail')
            elif verb == 'AUTH':
                self._say('235 accepted (devmail checks no passwords)')
            elif verb == 'MAIL':
                rcpts = []
                self._say('250 ok')
            elif verb == 'RCPT':
                rcpts.append(cmd[8:].strip().strip('<>'))
                self._say('250 ok')
            elif verb == 'DATA':
                self._say('354 end with a dot')
                lines = []
                while True:
                    line = self.rfile.readline()
                    if not line or line in (b'.\r\n', b'.\n'):
                        break
                    lines.append(line[1:] if line.startswith(b'..') else line)
                self._keep(b''.join(lines), rcpts)
                self._say('250 kept')
            elif verb == 'RSET':
                rcpts = []
                self._say('250 ok')
            elif verb == 'NOOP':
                self._say('250 ok')
            elif verb == 'QUIT':
                self._say('221 bye')
                return
            else:
                self._say('502 not supported here')

    def _keep(self, data, rcpts):
        global _count
        with _lock:
            _count += 1
            name = time.strftime('%Y%m%d-%H%M%S') + f'-{_count}.eml'
        os.makedirs(self.folder, exist_ok=True)
        with open(os.path.join(self.folder, name), 'wb') as f:
            f.write(data)
        msg = message_from_bytes(data, policy=policy.default)
        body = msg.get_body(('plain',))
        text = body.get_content() if body else ''
        print(f'[devmail] {time.strftime("%H:%M:%S")} to {", ".join(rcpts)}: {msg["subject"]}  ({name})', flush=True)
        for link in re.findall(r'https?://\S+', text):
            print(f'[devmail]   link: {link}', flush=True)


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def start(port=2525, folder='mail'):
    """Starts the catcher in a background thread; returns the server."""
    handler = type('Handler', (_Handler,), {'folder': os.path.abspath(folder)})
    server = _Server(('127.0.0.1', port), handler)
    threading.Thread(target=server.serve_forever, name='devmail', daemon=True).start()
    print(f'[devmail] catching email on 127.0.0.1:{port}, kept in {os.path.abspath(folder)}', flush=True)
    return server


if __name__ == '__main__':
    p = argparse.ArgumentParser(description='Catch emails locally instead of sending them.')
    p.add_argument('--port', type=int, default=2525)
    p.add_argument('--folder', default=os.path.join('.dev', 'mail'))
    a = p.parse_args()
    start(a.port, a.folder)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
