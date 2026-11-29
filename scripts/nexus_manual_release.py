"""Split and reassemble the ISO and UPDATE from a manual Nexus prerelease."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

PART_BYTES = 1024 ** 3
BUFFER_BYTES = 4 * 1024 ** 2
MANIFEST = 'HarborOS-parts.json'


def filenames(version):
    if not isinstance(version, str) or not re.fullmatch(r'26\.04\.0-[0-9]{8}-[0-9]{6}', version):
        raise ValueError('Invalid release version')
    return {'iso': f'TrueNAS-SCALE-{version}-HarborOS.iso', 'update': f'TrueNAS-SCALE-{version}.update'}


def part_name(name, index, count):
    return f'{name}.part{index:04d}-of-{count:04d}'


def split(source, output, version):
    names = filenames(version)
    output.mkdir(parents=True, exist_ok=False)
    rows = {}
    for kind, name in names.items():
        path = source / name
        size = path.stat().st_size
        if size <= 0:
            raise ValueError(f'Empty artifact: {name}')
        count = (size + PART_BYTES - 1) // PART_BYTES
        whole = hashlib.sha256()
        parts = []
        with path.open('rb') as src:
            for index in range(1, count + 1):
                part = part_name(name, index, count)
                remaining = min(PART_BYTES, size - (index - 1) * PART_BYTES)
                length = remaining
                digest = hashlib.sha256()
                with (output / part).open('xb') as dest:
                    while remaining:
                        block = src.read(min(BUFFER_BYTES, remaining))
                        if not block:
                            raise ValueError(f'Source truncated: {name}')
                        dest.write(block)
                        digest.update(block)
                        whole.update(block)
                        remaining -= len(block)
                parts.append(dict(name=part, bytes=length, sha256=digest.hexdigest()))
            if src.read(1):
                raise ValueError(f'Source size changed: {name}')
        expected = (source / (name + '.sha256')).read_text().split()[0]
        if whole.hexdigest() != expected:
            raise ValueError(f'Source checksum mismatch: {name}')
        rows[kind] = dict(name=name, bytes=size, sha256=expected, parts=parts)
    data = dict(schema_version=1, system_version=version, artifacts=rows)
    (output / MANIFEST).write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    with (output / 'SHA256SUMS').open('x', encoding='ascii', newline='\n') as sums:
        for row in rows.values():
            for entry in [row, *row['parts']]:
                sums.write(f"{entry['sha256']}  {entry['name']}\n")


def join(parts, output, kind):
    data = json.loads((parts / MANIFEST).read_bytes())
    names = filenames(data['system_version'])
    if data['schema_version'] != 1 or set(data['artifacts']) != set(names):
        raise ValueError('Invalid parts manifest')
    output.mkdir(parents=True, exist_ok=True)
    for key in names if kind == 'both' else [kind]:
        row = data['artifacts'][key]
        name = names[key]
        if row['name'] != name or not re.fullmatch('[0-9a-f]{64}', row['sha256']):
            raise ValueError('Invalid artifact identity')
        target = output / name
        if os.path.lexists(target):
            raise FileExistsError(target)
        chunks = row['parts']
        if not chunks or len(chunks) > 9999:
            raise ValueError('Invalid part count')
        whole = hashlib.sha256()
        size = 0
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=output, prefix=name + '.', suffix='.partial', delete=False) as dest:
                tmp = Path(dest.name)
                for index, entry in enumerate(chunks, 1):
                    expected = part_name(name, index, len(chunks))
                    if entry['name'] != expected or not 0 < entry['bytes'] <= PART_BYTES:
                        raise ValueError('Invalid part identity or length')
                    part = parts / expected
                    if part.is_symlink() or not part.is_file() or part.stat().st_size != entry['bytes']:
                        raise ValueError(f'Unexpected part: {expected}')
                    digest = hashlib.sha256()
                    with part.open('rb') as src:
                        while block := src.read(BUFFER_BYTES):
                            digest.update(block)
                            whole.update(block)
                            size += len(block)
                            dest.write(block)
                    if digest.hexdigest() != entry['sha256']:
                        raise ValueError(f'Part checksum mismatch: {expected}')
            if size != row['bytes'] or whole.hexdigest() != row['sha256']:
                raise ValueError(f'Whole artifact checksum mismatch: {name}')
            # Create the verified destination atomically without replacing an existing file.
            if os.name == 'nt':
                tmp.rename(target)
            else:
                os.link(tmp, target)
            print(whole.hexdigest(), target)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='command', required=True)
    pack = actions.add_parser('split')
    pack.add_argument('source', type=Path)
    pack.add_argument('output', type=Path)
    pack.add_argument('version')
    unpack = actions.add_parser('join')
    unpack.add_argument('kind', choices=['iso', 'update', 'both'])
    unpack.add_argument('--parts', type=Path, default=Path(__file__).resolve().parent)
    unpack.add_argument('--output', type=Path, default=Path.cwd())
    args = parser.parse_args()
    if args.command == 'split':
        split(args.source, args.output, args.version)
    else:
        join(args.parts, args.output, args.kind)
