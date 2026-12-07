"""Packaging hook: the user guides in docs/ go into the package as fleetwarden/docs, where the portal's Help section reads
them. Everything else is configured in pyproject.toml."""
import glob
import os
import shutil

from setuptools import setup
from setuptools.command.build_py import build_py


class BuildWithDocs(build_py):
    def run(self):
        super().run()
        dest = os.path.join(self.build_lib, 'fleetwarden', 'docs')
        os.makedirs(dest, exist_ok=True)
        for path in glob.glob(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'docs', '*.md')):
            shutil.copy2(path, dest)


setup(cmdclass={'build_py': BuildWithDocs})
