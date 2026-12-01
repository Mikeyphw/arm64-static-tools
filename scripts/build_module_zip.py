#!/usr/bin/env python3
"""Deterministically serialize an AST staging tree without following links."""
import argparse
from pathlib import Path
import shutil
import stat
import zipfile


def build(stage, output):
    stage, output = Path(stage), Path(output)
    if not stage.is_dir() or stage.is_symlink() or output.exists() or output.is_symlink():
        raise ValueError('Expected a fresh staging directory and new ZIP path')
    if output.resolve().is_relative_to(stage.resolve()):
        raise ValueError('ZIP output cannot be inside staging tree')
    with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(stage.rglob('*'), key=lambda x: x.relative_to(stage).as_posix()):
            st = path.lstat()
            if stat.S_ISDIR(st.st_mode):
                continue
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise ValueError('Unsafe staging entry: ' + str(path.relative_to(stage)))
            info = zipfile.ZipInfo(path.relative_to(stage).as_posix(), (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | (0o755 if st.st_mode & 0o111 else 0o644)) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            with path.open('rb') as source, archive.open(info, 'w') as target:
                shutil.copyfileobj(source, target, 1024 * 1024)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    build(args.stage, args.output)


if __name__ == '__main__':
    main()
