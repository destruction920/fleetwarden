"""
The development portal: the code in this checkout, run directly, with its own data folder and a mail catcher.
Web page changes (static/) show on a browser refresh; Python changes need a restart. An installed portal is never
touched. See docs/development.md.

    python tools/dev.py [--dir .dev] [--port 8090] [--mail-port 2525] [--fresh]

  --dir     the dev folder: data in <dir>/home, caught emails in <dir>/mail, settings in <dir>/dev.conf
            (default: $FLEETWARDEN_DEV_DIR, otherwise .dev in the checkout)
  --fresh   start from an empty portal (the old data is moved to <dir>/old-<time>, not deleted)
"""
import argparse
import os
import runpy
import shutil
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    p = argparse.ArgumentParser(description='Run the development portal.')
    p.add_argument('--dir', default=os.environ.get('FLEETWARDEN_DEV_DIR') or os.path.join(HERE, '.dev'),
                   help='dev folder: data, caught emails and dev.conf (default: $FLEETWARDEN_DEV_DIR or .dev)')
    p.add_argument('--port', type=int, default=8090)
    p.add_argument('--mail-port', type=int, default=2525)
    p.add_argument('--fresh', action='store_true', help='start from an empty portal (the old dev data is kept aside)')
    a = p.parse_args()
    a.dir = os.path.abspath(a.dir)
    a.home = os.path.join(a.dir, 'home')
    if a.fresh and os.path.isdir(a.home) and os.listdir(a.home):
        aside = os.path.join(os.path.dirname(a.home), 'old-' + time.strftime('%Y%m%d-%H%M%S'))
        shutil.move(a.home, aside)
        print(f'[dev] the previous dev data is in {aside}', flush=True)
    os.makedirs(a.home, exist_ok=True)
    conf = os.path.join(a.dir, 'dev.conf')               # the same format as the service's service.conf
    if os.path.exists(conf):
        with open(conf, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    k, v = line.split('=', 1)
                    os.environ[k.strip()] = v.strip()
                    print(f'[dev] {k.strip()} from dev.conf', flush=True)
    sys.path.insert(0, HERE)
    sys.path.insert(0, os.path.join(HERE, 'tools'))
    import devmail
    devmail.start(a.mail_port, os.path.join(os.path.dirname(a.home), 'mail'))
    os.chdir(HERE)
    print(f'[dev] portal from {HERE}, data in {a.home}, http://127.0.0.1:{a.port}', flush=True)
    sys.argv = ['fleetwarden', '--home', a.home, '--port', str(a.port)]
    runpy.run_module('fleetwarden', run_name='__main__')


if __name__ == '__main__':
    main()
