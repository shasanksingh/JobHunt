import argparse,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import db
p=argparse.ArgumentParser();p.add_argument('--email',required=True);args=p.parse_args()
rows=db.query('SELECT id FROM users WHERE email=?',(args.email.strip().lower(),))
if not rows:raise SystemExit('Register this account first.')
db.execute("INSERT INTO user_roles VALUES(?,'admin') ON CONFLICT(user_id) DO UPDATE SET role='admin'",(rows[0]['id'],))
print('Administrator access granted to the registered account.')
