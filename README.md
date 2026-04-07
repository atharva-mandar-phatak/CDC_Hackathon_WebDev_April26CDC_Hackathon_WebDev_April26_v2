# BuildSpace

A hackathon-ready developer collaboration platform built with Flask, SQLite, and Jinja.

## What it includes

- User signup and login
- Seeded admin account with username/password `admin / admin`
- Separate admin and user dashboards
- Developer profiles with skills, interests, and bio
- Project creation and join flow
- Opportunity board
- Community activity feed
- Responsive UI for desktop and mobile

## Run locally

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python app.py
```

Open `http://127.0.0.1:5000`.

## Demo credentials

- Admin username: `admin`
- Admin password: `admin`

## Notes

- The SQLite database is created automatically as `buildspace.db`.
- Sample projects and opportunities are seeded for a better demo experience.
- Regular users have limited access, while admins can manage users, projects, and opportunities.
