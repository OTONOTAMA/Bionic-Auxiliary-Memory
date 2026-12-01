from pathlib import Path
import argparse, hashlib, json, re, zipfile

ROOT = Path(__file__).resolve().parent

def digest(data):
    return hashlib.sha256(data).hexdigest()

def source_files():
    for file in sorted(ROOT.rglob('*')):
        rel = file.relative_to(ROOT)
        if not file.is_file() or rel.as_posix() == 'MANIFEST.sha256.json' or '__pycache__' in rel.parts:
            continue
        if file.is_symlink() or file.suffix not in ('.py', '.json', '.sql', '.md'):
            raise ValueError(f'unexpected package member: {rel}')
        raw = file.read_bytes()
        content = raw.decode('utf-8', 'strict')
        if re.search(r'(?i)\b(?:h[i]roy|HP[_]Codex|OTONOTAMA\/[^ \r\n]+\/settings|github_pat_[A-Za-z0-9_]{25,})\b|[A-Z]:[\\/]+Users[\\/]+(?!<)[\w.-]+|gh[pousr]_[A-Za-z0-9]{25,}|-----BEGIN [A-Z ]*PRIVATE KEY-----', content):
            raise ValueError(f'private data marker: {rel}')
        if file.suffix == '.py':
            compile(raw, str(rel), 'exec')
        if file.suffix == '.json':
            json.loads(raw)
        yield rel.as_posix(), raw

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--verify', action='store_true')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    files = dict(source_files())
    manifest = (json.dumps({'version': '1.1.0', 'runtime': '1.1-codex-r2', 'files': [
        {'path': path, 'size': len(raw), 'sha256': digest(raw)} for path, raw in files.items()
    ]}, indent=2, sort_keys=True) + '\n').encode()
    if args.verify:
        if (ROOT / 'MANIFEST.sha256.json').read_bytes() != manifest:
            raise SystemExit('manifest mismatch')
        print(f'PASS: {len(files)} manifest entries')
        return
    if not args.output or ROOT in args.output.resolve().parents:
        parser.error('--output must be a ZIP path outside the source directory')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    (ROOT / 'MANIFEST.sha256.json').write_bytes(manifest)
    files['MANIFEST.sha256.json'] = manifest
    with zipfile.ZipFile(args.output, 'w') as archive:
        for name, raw in sorted(files.items()):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o100644 << 16
            archive.writestr(info, raw, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(args.output) as archive:
        if archive.testzip() is not None or set(archive.namelist()) != set(files):
            raise SystemExit('archive integrity failure')
        for name, raw in files.items():
            if archive.read(name) != raw:
                raise SystemExit(f'archive bytes differ: {name}')
    checksum = digest(args.output.read_bytes())
    args.output.with_name('SHA256SUMS.txt').write_text(f'{checksum}  {args.output.name}\n', encoding='utf-8', newline='\n')
    print(f'PASS: {len(files)-1} manifest entries, SHA-256 {checksum}')

if __name__ == '__main__':
    main()
