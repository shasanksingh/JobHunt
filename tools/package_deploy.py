"""Build a source-only Vercel ZIP. Never include .env, databases, backups or sessions."""
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ['vercel.json','pyproject.toml','uv.lock','requirements.txt','requirements.lock','.vercelignore']


def files():
    paths = [ROOT/name for name in CONFIG]
    for directory in ['app','static','data']:
        paths.extend(p for p in (ROOT/directory).rglob('*') if p.is_file())
    return sorted(p for p in paths if '__pycache__' not in p.parts and not p.name.startswith('.env') and p.suffix not in {'.pyc','.sqlite','.db','.log'})


def main():
    output = ROOT/'.local/exports/JobHunt-vercel-source.zip'
    output.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
        for path in files():
            archive.write(path,path.relative_to(ROOT).as_posix())
    print(output)


if __name__=='__main__':main()
