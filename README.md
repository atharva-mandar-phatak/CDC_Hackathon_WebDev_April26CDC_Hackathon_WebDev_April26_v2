# BuildSpace

A hackathon-ready developer collaboration platform built with Flask, SQLite, and Jinja.

## What it includes

- User signup and login
- Seeded admin account with username/password `admin / admin`
- Separate admin and user dashboards
- Developer profiles with skills, interests, and bio
- Connection requests and accepted connections
- Project creation and join flow
- Opportunity board with direct applications
- Community activity feed
- Floating AI guide chatbot powered by Gemini when configured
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

## Gemini setup

Add your Gemini key in `.env`:

```env
GEMINI_API_KEY=your_key_here
GEMINI_MODEL=gemini-3-flash-preview
```

## Notes

- The SQLite database is created automatically as `buildspace.db`.
- Sample projects and opportunities are seeded for a better demo experience.
- Two demo users are seeded so the networking feature looks alive immediately.
- Regular users have limited access, while admins can manage users, projects, and opportunities.
