from __future__ import annotations

import os
import sqlite3
from datetime import datetime
from functools import wraps
from pathlib import Path

import requests
from flask import Flask, abort, flash, g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*_args, **_kwargs):
        return False

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

app = Flask(__name__)
app.config.update(
    SECRET_KEY="buildspace-hackathon-secret",
    DATABASE=str(BASE_DIR / "buildspace.db"),
)


def load_dotenv() -> None:
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and value:
            os.environ.setdefault(key, value)


load_dotenv()


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        db = sqlite3.connect(app.config["DATABASE"])
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        g.db = db
    return g.db


def query_db(query: str, params: tuple = (), one: bool = False):
    cursor = get_db().execute(query, params)
    rows = cursor.fetchall()
    cursor.close()
    if one:
        return rows[0] if rows else None
    return rows


@app.teardown_appcontext
def close_db(_exception=None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db() -> None:
    schema_path = BASE_DIR / "schema.sql"
    get_db().executescript(schema_path.read_text(encoding="utf-8"))
    get_db().commit()


def display_name(user) -> str:
    if user is None:
        return "Community"
    name = (user["name"] or "").strip()
    return name or user["username"]


def get_gemini_api_key() -> str | None:
    return os.environ.get("GEMINI_API_KEY")


def get_site_assistant_context() -> str:
    opportunities = query_db(
        """
        SELECT
            o.title,
            o.description,
            o.category,
            o.skills_needed,
            IFNULL(NULLIF(u.name, ''), u.username) AS author_name
        FROM opportunities o
        JOIN users u ON u.id = o.posted_by_id
        ORDER BY o.created_at DESC
        LIMIT 6
        """
    )
    projects = query_db(
        """
        SELECT
            p.title,
            p.description,
            p.tech_stack,
            p.stage,
            p.open_roles,
            IFNULL(NULLIF(u.name, ''), u.username) AS owner_name
        FROM projects p
        JOIN users u ON u.id = p.owner_id
        ORDER BY p.created_at DESC
        LIMIT 6
        """
    )
    summary_lines = [
        "BuildSpace site context for the assistant:",
        "The assistant should use this information to help users discover opportunities and collaborations.",
    ]
    developer_count = query_db("SELECT COUNT(*) AS total FROM users WHERE role = 'user'", one=True)["total"]
    opportunity_count = query_db("SELECT COUNT(*) AS total FROM opportunities", one=True)["total"]
    project_count = query_db("SELECT COUNT(*) AS total FROM projects", one=True)["total"]
    summary_lines.append(f"Developers on the platform: {developer_count}.")
    summary_lines.append(f"Open opportunities: {opportunity_count}.")
    summary_lines.append(f"Active projects: {project_count}.")

    if projects:
        summary_lines.append("\nTop projects:")
        for project in projects:
            summary_lines.append(
                f"- {project['title']} (stage: {project['stage']}) by {project['owner_name']}. "
                f"Tech stack: {project['tech_stack']}. Roles: {project['open_roles'] or 'Not specified'}. "
                f"Description: {project['description']}"
            )
    else:
        summary_lines.append("- There are no seeded projects currently available.")

    if opportunities:
        summary_lines.append("\nOpen opportunities:")
        for opportunity in opportunities:
            summary_lines.append(
                f"- {opportunity['title']} ({opportunity['category']}) posted by {opportunity['author_name']}. "
                f"Skills needed: {opportunity['skills_needed'] or 'Not specified'}. "
                f"Description: {opportunity['description']}"
            )
    else:
        summary_lines.append("- There are no seeded opportunities currently available.")

    summary_lines.append(
        "Use this contextual information only to answer questions about opportunities, collaborations, projects, and the BuildSpace platform. "
        "If a question is outside of this context, politely explain that the assistant only knows about the current site data."
    )
    return "\n".join(summary_lines)


def extract_gemini_response_text(api_response: dict) -> str | None:
    candidates = api_response.get("candidates")
    if isinstance(candidates, list) and candidates:
        first_candidate = candidates[0]
        if isinstance(first_candidate, dict):
            content = first_candidate.get("content")
            if isinstance(content, dict):
                parts = content.get("parts")
                if isinstance(parts, list) and parts:
                    first_part = parts[0]
                    if isinstance(first_part, dict):
                        if text := first_part.get("text"):
                            return text.strip()
    return None


def generate_assistant_response(user_message: str, context: str) -> str:
    api_key = get_gemini_api_key()
    if not api_key:
        raise RuntimeError(
            "The assistant is not configured. Please set GEMINI_API_KEY in a local .env file."
        )

    system_prompt = (
        "You are the BuildSpace helper assistant."
        "project collaboration options, required skills, and how users can take action on the site. Keep answers friendly, accurate, concise, and relevant. "
        "Do not fabricate information outside the given BuildSpace context. If the question is not about this site, explain that you can only answer based on BuildSpace data."
    )
    full_prompt = (
        f"{system_prompt}\n\nContext:\n{context}\n\nUser question: {user_message}\n"
        "Answer with the most useful information and mention where the user can find more details on the site if needed."
    )

    response = requests.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}",
        headers={
            "Content-Type": "application/json",
        },
        json={
            "contents": [
                {
                    "parts": [
                        {
                            "text": full_prompt
                        }
                    ]
                }
            ],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": 450,
            },
        },
        timeout=100,
    )
    response.raise_for_status()
    api_data = response.json()
    assistant_text = extract_gemini_response_text(api_data)
    return assistant_text or "I wasn't able to produce a helpful answer from the assistant. Please try again with a different question."


def log_activity(
    actor_id: int | None,
    activity_type: str,
    message: str,
    related_type: str | None = None,
    related_id: int | None = None,
) -> None:
    db = get_db()
    db.execute(
        """
        INSERT INTO activities (actor_id, activity_type, message, related_type, related_id)
        VALUES (?, ?, ?, ?, ?)
        """,
        (actor_id, activity_type, message, related_type, related_id),
    )
    db.commit()


def get_public_feed(limit: int = 8):
    placeholders = ",".join("?" for _ in PUBLIC_FEED_EXCLUDED_TYPES)
    return query_db(
        f"""
        SELECT
            a.*,
            IFNULL(NULLIF(u.name, ''), u.username) AS actor_name
        FROM activities a
        LEFT JOIN users u ON u.id = a.actor_id
        WHERE a.activity_type NOT IN ({placeholders})
        ORDER BY a.created_at DESC
        LIMIT ?
        """,
        (*PUBLIC_FEED_EXCLUDED_TYPES, limit),
    )


def gemini_is_configured() -> bool:
    return bool(os.getenv("GEMINI_API_KEY"))


def get_chatbot_system_prompt(user) -> str:
    return (
        "You are BuildSpace Guide, a concise and friendly navigation assistant for a Flask web app called BuildSpace. "
        "Your job is to help users understand what each section of the website does and what they should do next. "
        "Important routes and uses: "
        "/dashboard = overview, quick stats, suggested projects, connection requests and community feed. "
        "/developers = browse developers, search skills, send connection requests. "
        "/connections = incoming requests, accepted connections, sent requests and suggested people. "
        "/projects = create projects, browse projects and join existing ones. "
        "/opportunities = post opportunities and apply to openings with a short message. "
        "/profile = update bio, skills, interests and personal details. "
        "/admin/dashboard = admin-only oversight for users, projects, opportunities and platform activity. "
        "Keep answers short, practical, and specific to this website. "
        "If asked about technical setup, explain that Gemini API key goes into the .env file as GEMINI_API_KEY. "
        "If the answer depends on permissions, mention whether the current user is an admin or standard user. "
        f"Current user role: {user['role'] if user else 'guest'}."
    )


def get_local_chatbot_reply(message: str, user) -> str:
    lower_message = message.lower()
    route_hints = [
        ("dashboard", "Open Dashboard to see your stats, suggested projects, pending requests, and activity."),
        ("developer", "Go to Developers to search people by skills and send connection requests."),
        ("connection", "Open Connections to manage incoming requests, accepted contacts, and sent requests."),
        ("project", "Use Projects to create a new project or join an existing team."),
        ("opportunit", "Use Opportunities to post openings or apply to one with a short message."),
        ("profile", "Open Profile to update your bio, skills, interests, and email."),
        ("admin", "Admin controls are under the Admin dashboard and are available only for the admin account."),
        ("api", "Add your Gemini API key to the .env file as GEMINI_API_KEY and restart the app."),
    ]
    for keyword, reply in route_hints:
        if keyword in lower_message:
            return reply

    if user and user["role"] == "admin":
        return "As admin, your best starting point is the Admin dashboard for moderation, then Projects and Opportunities to verify demo content."
    if user:
        return "A good next step is Dashboard for your overview, then Developers or Projects depending on whether you want teammates or want to build."
    return "Start by creating an account or logging in, then use Dashboard, Developers, Projects, and Opportunities to explore the platform."


def get_chatbot_reply(message: str, user) -> str:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model_name = os.getenv("GEMINI_MODEL", "gemini-3-flash-preview").strip() or "gemini-3-flash-preview"
    if not api_key:
        return get_local_chatbot_reply(message, user)

    try:
        from google import genai
    except ImportError:
        return get_local_chatbot_reply(message, user)

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=model_name,
            contents=f"User question: {message}",
            config={
                "system_instruction": get_chatbot_system_prompt(user),
                "temperature": 0.4,
                "max_output_tokens": 220,
            },
        )
        text = getattr(response, "text", "") or ""
        return text.strip() or get_local_chatbot_reply(message, user)
    except Exception:
        return get_local_chatbot_reply(message, user)


def get_connection_ids(user_id: int) -> set[int]:
    rows = query_db(
        """
        SELECT
            CASE
                WHEN requester_id = ? THEN addressee_id
                ELSE requester_id
            END AS connection_id
        FROM friend_requests
        WHERE status = 'accepted'
          AND (requester_id = ? OR addressee_id = ?)
        """,
        (user_id, user_id, user_id),
    )
    return {row["connection_id"] for row in rows}


def get_pending_request_count(user_id: int) -> int:
    row = query_db(
        "SELECT COUNT(*) AS total FROM friend_requests WHERE addressee_id = ? AND status = 'pending'",
        (user_id,),
        one=True,
    )
    return row["total"]


def get_connection_state(user_id: int, other_user_id: int) -> str:
    if user_id == other_user_id:
        return "self"

    record = query_db(
        """
        SELECT *
        FROM friend_requests
        WHERE (requester_id = ? AND addressee_id = ?)
           OR (requester_id = ? AND addressee_id = ?)
        ORDER BY id DESC
        LIMIT 1
        """,
        (user_id, other_user_id, other_user_id, user_id),
        one=True,
    )

    if record is None:
        return "none"
    if record["status"] == "accepted":
        return "connected"
    if record["status"] == "pending":
        if record["requester_id"] == user_id:
            return "outgoing"
        return "incoming"
    return "none"


def attach_relationship_state(developers, viewer_id: int):
    enriched = []
    for developer in developers:
        item = dict(developer)
        item["connection_state"] = get_connection_state(viewer_id, developer["id"])
        enriched.append(item)
    return enriched


def seed_data() -> None:
    db = get_db()
    admin = query_db("SELECT * FROM users WHERE username = ?", ("admin",), one=True)
    if admin is None:
        db.execute(
            """
            INSERT INTO users (username, name, email, password_hash, role, bio, skills, interests)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "admin",
                "BuildSpace Admin",
                "admin@buildspace.local",
                generate_password_hash("admin"),
                "admin",
                "Platform owner for the hackathon demo. Uses this account to manage projects, users, and opportunities.",
                "Community Building, Product Strategy, Python, Flask",
                "Hackathons, Open Source, Team Formation",
            ),
        )
        db.commit()
        admin = query_db("SELECT * FROM users WHERE username = ?", ("admin",), one=True)
        log_activity(admin["id"], "admin_seed", "BuildSpace admin account was initialized for the demo.")

    admin_id = admin["id"]

    demo_user = query_db("SELECT * FROM users WHERE username = ?", ("demo_user",), one=True)
    if demo_user is None:
        db.execute(
            """
            INSERT INTO users (username, name, email, password_hash, role, bio, skills, interests)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "demo_user",
                "Demo User",
                "demo@buildspace.local",
                generate_password_hash("demo"),
                "user",
                "Demo user for testing opportunities.",
                "Python, Flask",
                "Hackathons",
            ),
        )
        db.commit()
        demo_user = query_db("SELECT * FROM users WHERE username = ?", ("demo_user",), one=True)

    demo_id = demo_user["id"]

    user_count = query_db("SELECT COUNT(*) AS total FROM users WHERE role = 'user'", one=True)["total"]
    if user_count == 0:
        demo_users = [
            (
                "riya",
                "Riya Sen",
                "riya@buildspace.local",
                generate_password_hash("demo123"),
                "Builder who loves clean interfaces, product storytelling, and hackathon demos.",
                "UI Design, React, Product Thinking, CSS",
                "Hackathons, Design Systems, Frontend",
            ),
            (
                "arjun",
                "Arjun Mehta",
                "arjun@buildspace.local",
                generate_password_hash("demo123"),
                "Backend-focused student developer who enjoys Python APIs, automation, and team workflows.",
                "Python, Flask, APIs, SQLite",
                "Open Source, Backend, Developer Tools",
            ),
        ]
        db.executemany(
            """
            INSERT INTO users (username, name, email, password_hash, role, bio, skills, interests)
            VALUES (?, ?, ?, ?, 'user', ?, ?, ?)
            """,
            demo_users,
        )
        db.commit()
        for user in query_db("SELECT id, name FROM users WHERE username IN ('riya', 'arjun')"):
            log_activity(user["id"], "demo_user_seed", f"{user['name']} joined the BuildSpace demo network.")

    project_count = query_db("SELECT COUNT(*) AS total FROM projects", one=True)["total"]
    if project_count == 0:
        seed_projects = [
            (
                "HackSprint Finder",
                "A student-first portal to discover hackathons, shortlist teammates, and track deliverables in one place.",
                "Flask, SQLite, HTML, CSS",
                "Prototype",
                "Frontend teammate, UI storyteller, QA volunteer",
                admin_id,
            ),
            (
                "OpenSource Onboarding Kit",
                "A project to match beginners with curated open-source issues and lightweight mentorship circles.",
                "Python, Jinja, REST APIs",
                "Building",
                "Python contributors, Docs writer, Outreach lead",
                admin_id,
            ),
            (
                "Campus Connect",
                "A platform to connect students for study groups and project collaborations.",
                "React, Node.js, MongoDB",
                "Ideation",
                "Backend developer, UI designer",
                demo_id,
            ),
        ]
        db.executemany(
            """
            INSERT INTO projects (title, description, tech_stack, stage, open_roles, owner_id)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            seed_projects,
        )
        db.commit()
        for project in query_db("SELECT id, title, owner_id FROM projects ORDER BY id ASC LIMIT 3"):
            owner_name = "Admin" if project["owner_id"] == admin_id else "Demo user"
            log_activity(admin_id, "project_seed", f"{owner_name} launched the demo project '{project['title']}'.", "project", project["id"])

    opportunity_count = query_db("SELECT COUNT(*) AS total FROM opportunities", one=True)["total"]
    if opportunity_count == 0:
        seed_opportunities = [
            (
                "Hackathon team opening: frontend helper wanted",
                "Looking for someone who can help polish layouts, forms, and mobile responsiveness before tomorrow's demo.",
                "Hackathon Team Opening",
                "HTML, CSS, UX thinking",
                admin_id,
            ),
            (
                "Need teammates for an open-source campus project",
                "Seeking student developers interested in turning fragmented project discovery into a friendlier community platform.",
                "Looking for Teammates",
                "Python, Flask, Documentation",
                demo_id,
            ),
        ]
        db.executemany(
            """
            INSERT INTO opportunities (title, description, category, skills_needed, posted_by_id)
            VALUES (?, ?, ?, ?, ?)
            """,
            seed_opportunities,
        )
        db.commit()
        for opportunity in query_db("SELECT id, title, posted_by_id FROM opportunities ORDER BY id ASC LIMIT 2"):
            poster_name = "Admin" if opportunity["posted_by_id"] == admin_id else "Demo user"
            log_activity(
                opportunity["posted_by_id"],
                "opportunity_seed",
                f"{poster_name} posted the opportunity '{opportunity['title']}'.",
                "opportunity",
                opportunity["id"],
            )

    request_count = query_db("SELECT COUNT(*) AS total FROM friend_requests", one=True)["total"]
    if request_count == 0:
        riya = query_db("SELECT id, name FROM users WHERE username = 'riya'", one=True)
        arjun = query_db("SELECT id, name FROM users WHERE username = 'arjun'", one=True)
        if riya and arjun:
            db.execute(
                """
                INSERT INTO friend_requests (requester_id, addressee_id, status, responded_at)
                VALUES (?, ?, 'accepted', CURRENT_TIMESTAMP)
                """,
                (riya["id"], arjun["id"]),
            )
            db.commit()
            log_activity(riya["id"], "connection_seed", f"{riya['name']} and {arjun['name']} are now connected on BuildSpace.")

    application_count = query_db("SELECT COUNT(*) AS total FROM opportunity_applications", one=True)["total"]
    if application_count == 0:
        riya = query_db("SELECT id, name FROM users WHERE username = 'riya'", one=True)
        first_opportunity = query_db("SELECT id FROM opportunities ORDER BY id ASC LIMIT 1", one=True)
        if riya and first_opportunity:
            db.execute(
                """
                INSERT INTO opportunity_applications (opportunity_id, applicant_id, message, status)
                VALUES (?, ?, ?, 'submitted')
                """,
                (
                    first_opportunity["id"],
                    riya["id"],
                    "I can help with interface polish, layout consistency, and the final demo story.",
                ),
            )
            db.commit()


def current_user():
    if "current_user" in g:
        return g.current_user

    user_id = session.get("user_id")
    if not user_id:
        g.current_user = None
        return None

    user = query_db("SELECT * FROM users WHERE id = ?", (user_id,), one=True)
    if user is None:
        session.clear()
    g.current_user = user
    return user


@app.context_processor
def inject_globals():
    user = current_user()
    pending_requests = get_pending_request_count(user["id"]) if user and user["role"] != "admin" else 0
    return {
        "current_user": user,
        "pending_requests": pending_requests,
        "chatbot_enabled": gemini_is_configured(),
    }


@app.template_filter("tags")
def tags_filter(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


@app.template_filter("pretty_time")
def pretty_time(value: str | None) -> str:
    if not value:
        return ""
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", ""))
    except ValueError:
        try:
            parsed = datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return str(value)
    return parsed.strftime("%d %b %Y, %I:%M %p")


def login_required(view):
    @wraps(view)
    def wrapped_view(**kwargs):
        if current_user() is None:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login"))
        return view(**kwargs)

    return wrapped_view


def admin_required(view):
    @wraps(view)
    def wrapped_view(**kwargs):
        user = current_user()
        if user is None:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login"))
        if user["role"] != "admin":
            flash("That page is available only to admins.", "danger")
            return redirect(url_for("dashboard"))
        return view(**kwargs)

    return wrapped_view


def profile_completion(user) -> int:
    fields = [
        (user["name"] or "").strip(),
        (user["email"] or "").strip(),
        (user["bio"] or "").strip(),
        (user["skills"] or "").strip(),
        (user["interests"] or "").strip(),
    ]
    completed = sum(1 for field in fields if field)
    return int((completed / len(fields)) * 100)


@app.route("/")
def index():
    stats = {
        "developers": query_db("SELECT COUNT(*) AS total FROM users WHERE role = 'user'", one=True)["total"],
        "projects": query_db("SELECT COUNT(*) AS total FROM projects", one=True)["total"],
        "opportunities": query_db("SELECT COUNT(*) AS total FROM opportunities", one=True)["total"],
        "collaborations": query_db("SELECT COUNT(*) AS total FROM project_members", one=True)["total"],
    }
    recent_projects = query_db(
        """
        SELECT
            p.*,
            IFNULL(NULLIF(u.name, ''), u.username) AS owner_name,
            (SELECT COUNT(*) FROM project_members pm WHERE pm.project_id = p.id) + 1 AS member_count
        FROM projects p
        JOIN users u ON u.id = p.owner_id
        ORDER BY p.created_at DESC
        LIMIT 3
        """
    )
    recent_opportunities = query_db(
        """
        SELECT
            o.*,
            IFNULL(NULLIF(u.name, ''), u.username) AS author_name
        FROM opportunities o
        JOIN users u ON u.id = o.posted_by_id
        ORDER BY o.created_at DESC
        LIMIT 3
        """
    )
    recent_activity = get_public_feed(limit=6)
    return render_template(
        "index.html",
        stats=stats,
        recent_projects=recent_projects,
        recent_opportunities=recent_opportunities,
        recent_activity=recent_activity,
    )


@app.route("/register", methods=["GET", "POST"])
def register():
    if current_user():
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not username or not name or not email or not password:
            flash("All fields are required.", "danger")
            return render_template("register.html")
        if len(username) < 3:
            flash("Username should be at least 3 characters.", "danger")
            return render_template("register.html")
        if len(password) < 4:
            flash("Password should be at least 4 characters for this MVP.", "danger")
            return render_template("register.html")
        if query_db("SELECT id FROM users WHERE username = ?", (username,), one=True):
            flash("That username is already taken.", "danger")
            return render_template("register.html")
        if query_db("SELECT id FROM users WHERE email = ?", (email,), one=True):
            flash("That email is already registered.", "danger")
            return render_template("register.html")

        db = get_db()
        cursor = db.execute(
            """
            INSERT INTO users (username, name, email, password_hash, role)
            VALUES (?, ?, ?, ?, 'user')
            """,
            (username, name, email, generate_password_hash(password)),
        )
        db.commit()
        user_id = cursor.lastrowid
        session.clear()
        session["user_id"] = user_id
        log_activity(user_id, "signup", f"{name} joined BuildSpace and created a new developer account.")
        flash("Account created successfully. Welcome to BuildSpace.", "success")
        return redirect(url_for("dashboard"))

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user():
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        user = query_db("SELECT * FROM users WHERE username = ?", (username,), one=True)

        if user is None or not check_password_hash(user["password_hash"], password):
            flash("Invalid username or password.", "danger")
            return render_template("login.html")

        session.clear()
        session["user_id"] = user["id"]
        flash(f"Welcome back, {display_name(user)}.", "success")
        return redirect(url_for("dashboard"))

    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("index"))


@app.route("/dashboard")
@login_required
def dashboard():
    user = current_user()
    if user["role"] == "admin":
        return redirect(url_for("admin_dashboard"))

    connection_ids = get_connection_ids(user["id"])
    stats = {
        "profile_completion": profile_completion(user),
        "owned_projects": query_db("SELECT COUNT(*) AS total FROM projects WHERE owner_id = ?", (user["id"],), one=True)["total"],
        "joined_projects": query_db("SELECT COUNT(*) AS total FROM project_members WHERE user_id = ?", (user["id"],), one=True)["total"],
        "posted_opportunities": query_db("SELECT COUNT(*) AS total FROM opportunities WHERE posted_by_id = ?", (user["id"],), one=True)["total"],
        "connections": len(connection_ids),
        "pending_requests": get_pending_request_count(user["id"]),
        "applications_sent": query_db("SELECT COUNT(*) AS total FROM opportunity_applications WHERE applicant_id = ?", (user["id"],), one=True)["total"],
    }
    owned_projects = query_db(
        """
        SELECT
            p.*,
            (SELECT COUNT(*) FROM project_members pm WHERE pm.project_id = p.id) + 1 AS member_count
        FROM projects p
        WHERE p.owner_id = ?
        ORDER BY p.created_at DESC
        LIMIT 5
        """,
        (user["id"],),
    )
    joined_projects = query_db(
        """
        SELECT
            p.*,
            IFNULL(NULLIF(u.name, ''), u.username) AS owner_name
        FROM project_members pm
        JOIN projects p ON p.id = pm.project_id
        JOIN users u ON u.id = p.owner_id
        WHERE pm.user_id = ?
        ORDER BY pm.joined_at DESC
        LIMIT 5
        """,
        (user["id"],),
    )
    suggested_projects = query_db(
        """
        SELECT
            p.*,
            IFNULL(NULLIF(u.name, ''), u.username) AS owner_name,
            (SELECT COUNT(*) FROM project_members pm WHERE pm.project_id = p.id) + 1 AS member_count
        FROM projects p
        JOIN users u ON u.id = p.owner_id
        WHERE p.owner_id != ?
          AND p.id NOT IN (SELECT project_id FROM project_members WHERE user_id = ?)
        ORDER BY p.created_at DESC
        LIMIT 4
        """,
        (user["id"], user["id"]),
    )
    community_feed = get_public_feed(limit=8)
    incoming_requests = query_db(
        """
        SELECT
            fr.*,
            u.name,
            u.username,
            u.skills,
            u.bio
        FROM friend_requests fr
        JOIN users u ON u.id = fr.requester_id
        WHERE fr.addressee_id = ?
          AND fr.status = 'pending'
        ORDER BY fr.created_at DESC
        LIMIT 6
        """,
        (user["id"],),
    )
    suggested_people = attach_relationship_state(
        query_db(
            """
            SELECT
                u.*,
                (SELECT COUNT(*) FROM projects p WHERE p.owner_id = u.id) AS project_count
            FROM users u
            WHERE u.role = 'user'
              AND u.id != ?
            ORDER BY u.created_at DESC
            LIMIT 6
            """,
            (user["id"],),
        ),
        user["id"],
    )
    sent_applications = query_db(
        """
        SELECT
            oa.*,
            o.title AS opportunity_title,
            IFNULL(NULLIF(u.name, ''), u.username) AS owner_name
        FROM opportunity_applications oa
        JOIN opportunities o ON o.id = oa.opportunity_id
        JOIN users u ON u.id = o.posted_by_id
        WHERE oa.applicant_id = ?
        ORDER BY oa.created_at DESC
        LIMIT 5
        """,
        (user["id"],),
    )
    return render_template(
        "dashboard.html",
        stats=stats,
        owned_projects=owned_projects,
        joined_projects=joined_projects,
        suggested_projects=suggested_projects,
        community_feed=community_feed,
        incoming_requests=incoming_requests,
        suggested_people=suggested_people,
        sent_applications=sent_applications,
    )


@app.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    user = current_user()
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        bio = request.form.get("bio", "").strip()
        skills = request.form.get("skills", "").strip()
        interests = request.form.get("interests", "").strip()

        if not name or not email:
            flash("Name and email are required.", "danger")
            return redirect(url_for("profile"))

        existing_email = query_db(
            "SELECT id FROM users WHERE email = ? AND id != ?",
            (email, user["id"]),
            one=True,
        )
        if existing_email:
            flash("That email is already used by another account.", "danger")
            return redirect(url_for("profile"))

        db = get_db()
        db.execute(
            """
            UPDATE users
            SET name = ?, email = ?, bio = ?, skills = ?, interests = ?
            WHERE id = ?
            """,
            (name, email, bio, skills, interests, user["id"]),
        )
        db.commit()
        log_activity(user["id"], "profile_update", f"{name} refreshed their developer profile.")
        flash("Profile updated successfully.", "success")
        return redirect(url_for("profile"))

    created_projects = query_db(
        "SELECT id, title, stage, created_at FROM projects WHERE owner_id = ? ORDER BY created_at DESC LIMIT 6",
        (user["id"],),
    )
    joined_projects = query_db(
        """
        SELECT p.id, p.title, p.stage, p.created_at
        FROM project_members pm
        JOIN projects p ON p.id = pm.project_id
        WHERE pm.user_id = ?
        ORDER BY pm.joined_at DESC
        LIMIT 6
        """,
        (user["id"],),
    )
    return render_template(
        "profile.html",
        profile_user=query_db("SELECT * FROM users WHERE id = ?", (user["id"],), one=True),
        completion=profile_completion(user),
        created_projects=created_projects,
        joined_projects=joined_projects,
    )


@app.route("/developer/<username>")
def view_profile(username: str):
    profile_user = query_db("SELECT * FROM users WHERE username = ?", (username,), one=True)
    if profile_user is None:
        abort(404)

    created_projects = query_db(
        "SELECT id, title, stage, created_at FROM projects WHERE owner_id = ? ORDER BY created_at DESC LIMIT 6",
        (profile_user["id"],),
    )
    joined_projects = query_db(
        """
        SELECT p.id, p.title, p.stage, p.created_at
        FROM project_members pm
        JOIN projects p ON p.id = pm.project_id
        WHERE pm.user_id = ?
        ORDER BY pm.joined_at DESC
        LIMIT 6
        """,
        (profile_user["id"],),
    )
    return render_template(
        "public_profile.html",
        profile_user=profile_user,
        completion=profile_completion(profile_user),
        created_projects=created_projects,
        joined_projects=joined_projects,
        is_public=True,
    )


@app.route("/developers")
@login_required
def developers():
    user = current_user()
    search = request.args.get("q", "").strip()
    like_term = f"%{search}%"
    developers_list = attach_relationship_state(
        query_db(
        """
        SELECT
            u.*,
            (SELECT COUNT(*) FROM projects p WHERE p.owner_id = u.id) AS project_count,
            (SELECT COUNT(*) FROM project_members pm WHERE pm.user_id = u.id) AS collaboration_count
        FROM users u
        WHERE u.role = 'user'
          AND (? = '' OR u.name LIKE ? OR u.username LIKE ? OR u.skills LIKE ? OR u.interests LIKE ?)
        ORDER BY u.created_at DESC
        """,
        (search, like_term, like_term, like_term, like_term),
        ),
        user["id"],
    )
    return render_template("developers.html", developers=developers_list, search=search)


@app.route("/connections")
@login_required
def connections():
    user = current_user()
    if user["role"] == "admin":
        flash("Connections are designed for regular users in this MVP.", "warning")
        return redirect(url_for("admin_dashboard"))

    connections_list = query_db(
        """
        SELECT
            fr.created_at AS connected_at,
            u.*
        FROM friend_requests fr
        JOIN users u ON u.id = CASE
            WHEN fr.requester_id = ? THEN fr.addressee_id
            ELSE fr.requester_id
        END
        WHERE fr.status = 'accepted'
          AND (fr.requester_id = ? OR fr.addressee_id = ?)
        ORDER BY fr.responded_at DESC, fr.created_at DESC
        """,
        (user["id"], user["id"], user["id"]),
    )
    incoming_requests = query_db(
        """
        SELECT
            fr.*,
            u.name,
            u.username,
            u.skills,
            u.interests,
            u.bio
        FROM friend_requests fr
        JOIN users u ON u.id = fr.requester_id
        WHERE fr.addressee_id = ?
          AND fr.status = 'pending'
        ORDER BY fr.created_at DESC
        """,
        (user["id"],),
    )
    outgoing_requests = query_db(
        """
        SELECT
            fr.*,
            u.name,
            u.username,
            u.skills,
            u.interests,
            u.bio
        FROM friend_requests fr
        JOIN users u ON u.id = fr.addressee_id
        WHERE fr.requester_id = ?
          AND fr.status = 'pending'
        ORDER BY fr.created_at DESC
        """,
        (user["id"],),
    )
    suggested_people = attach_relationship_state(
        query_db(
            """
            SELECT
                u.*,
                (SELECT COUNT(*) FROM projects p WHERE p.owner_id = u.id) AS project_count
            FROM users u
            WHERE u.role = 'user'
              AND u.id != ?
            ORDER BY u.created_at DESC
            LIMIT 8
            """,
            (user["id"],),
        ),
        user["id"],
    )
    return render_template(
        "connections.html",
        connections=connections_list,
        incoming_requests=incoming_requests,
        outgoing_requests=outgoing_requests,
        suggested_people=suggested_people,
    )


@app.post("/connections/request/<int:user_id>")
@login_required
def send_connection_request(user_id: int):
    sender = current_user()
    if sender["role"] == "admin":
        flash("Admin accounts cannot send connection requests in this MVP.", "warning")
        return redirect(request.referrer or url_for("admin_dashboard"))
    if sender["id"] == user_id:
        flash("You cannot send a connection request to yourself.", "danger")
        return redirect(request.referrer or url_for("developers"))

    target = query_db("SELECT * FROM users WHERE id = ? AND role = 'user'", (user_id,), one=True)
    if target is None:
        abort(404)

    existing = query_db(
        """
        SELECT *
        FROM friend_requests
        WHERE (requester_id = ? AND addressee_id = ?)
           OR (requester_id = ? AND addressee_id = ?)
        ORDER BY id DESC
        LIMIT 1
        """,
        (sender["id"], user_id, user_id, sender["id"]),
        one=True,
    )
    if existing and existing["status"] == "accepted":
        flash("You are already connected with this user.", "warning")
        return redirect(request.referrer or url_for("developers"))
    if existing and existing["status"] == "pending":
        flash("A connection request is already pending between both of you.", "warning")
        return redirect(request.referrer or url_for("developers"))

    db = get_db()
    if existing:
        db.execute(
            """
            UPDATE friend_requests
            SET requester_id = ?, addressee_id = ?, status = 'pending', responded_at = NULL, created_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (sender["id"], user_id, existing["id"]),
        )
    else:
        db.execute(
            """
            INSERT INTO friend_requests (requester_id, addressee_id, status)
            VALUES (?, ?, 'pending')
            """,
            (sender["id"], user_id),
        )
    db.commit()
    log_activity(sender["id"], "connection_request", f"{display_name(sender)} sent a connection request to {display_name(target)}.")
    flash("Connection request sent.", "success")
    return redirect(request.referrer or url_for("developers"))


@app.post("/connections/<int:request_id>/accept")
@login_required
def accept_connection_request(request_id: int):
    user = current_user()
    connection_request = query_db(
        "SELECT * FROM friend_requests WHERE id = ? AND addressee_id = ?",
        (request_id, user["id"]),
        one=True,
    )
    if connection_request is None:
        abort(404)

    db = get_db()
    db.execute(
        """
        UPDATE friend_requests
        SET status = 'accepted', responded_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (request_id,),
    )
    db.commit()
    requester = query_db("SELECT * FROM users WHERE id = ?", (connection_request["requester_id"],), one=True)
    log_activity(user["id"], "connection_accept", f"{display_name(user)} connected with {display_name(requester)}.")
    flash("Connection request accepted.", "success")
    return redirect(request.referrer or url_for("connections"))


@app.post("/connections/<int:request_id>/reject")
@login_required
def reject_connection_request(request_id: int):
    user = current_user()
    connection_request = query_db(
        "SELECT * FROM friend_requests WHERE id = ? AND addressee_id = ?",
        (request_id, user["id"]),
        one=True,
    )
    if connection_request is None:
        abort(404)

    db = get_db()
    db.execute(
        """
        UPDATE friend_requests
        SET status = 'rejected', responded_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (request_id,),
    )
    db.commit()
    flash("Connection request declined.", "success")
    return redirect(request.referrer or url_for("connections"))


@app.route("/projects", methods=["GET", "POST"])
@login_required
def projects():
    user = current_user()
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()
        tech_stack = request.form.get("tech_stack", "").strip()
        stage = request.form.get("stage", "Prototype").strip()
        open_roles = request.form.get("open_roles", "").strip()

        if not title or not description or not tech_stack:
            flash("Title, description, and tech stack are required.", "danger")
            return redirect(url_for("projects"))

        db = get_db()
        cursor = db.execute(
            """
            INSERT INTO projects (title, description, tech_stack, stage, open_roles, owner_id)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (title, description, tech_stack, stage, open_roles, user["id"]),
        )
        db.commit()
        project_id = cursor.lastrowid
        log_activity(user["id"], "project_created", f"{display_name(user)} launched the project '{title}'.", "project", project_id)
        flash("Project created successfully.", "success")
        return redirect(url_for("projects"))

    search = request.args.get("q", "").strip()
    like_term = f"%{search}%"
    project_rows = query_db(
        """
        SELECT
            p.*,
            IFNULL(NULLIF(u.name, ''), u.username) AS owner_name,
            (SELECT COUNT(*) FROM project_members pm WHERE pm.project_id = p.id) + 1 AS member_count,
            EXISTS(SELECT 1 FROM project_members pm2 WHERE pm2.project_id = p.id AND pm2.user_id = ?) AS already_joined
        FROM projects p
        JOIN users u ON u.id = p.owner_id
        WHERE (? = '' OR p.title LIKE ? OR p.description LIKE ? OR p.tech_stack LIKE ? OR p.open_roles LIKE ?)
        ORDER BY p.created_at DESC
        """,
        (user["id"], search, like_term, like_term, like_term, like_term),
    )
    return render_template("projects.html", projects=project_rows, search=search)


@app.post("/projects/<int:project_id>/join")
@login_required
def join_project(project_id: int):
    user = current_user()
    project = query_db("SELECT * FROM projects WHERE id = ?", (project_id,), one=True)
    if project is None:
        abort(404)

    if project["owner_id"] == user["id"]:
        flash("You already own this project.", "warning")
        return redirect(url_for("projects"))

    existing_member = query_db(
        "SELECT id FROM project_members WHERE project_id = ? AND user_id = ?",
        (project_id, user["id"]),
        one=True,
    )
    if existing_member:
        flash("You have already joined this project.", "warning")
        return redirect(url_for("projects"))

    db = get_db()
    db.execute(
        "INSERT INTO project_members (project_id, user_id, member_role) VALUES (?, ?, ?)",
        (project_id, user["id"], "Collaborator"),
    )
    db.commit()
    log_activity(user["id"], "project_joined", f"{display_name(user)} joined the project '{project['title']}'.", "project", project_id)
    flash("You joined the project successfully.", "success")
    return redirect(url_for("projects"))


@app.route("/opportunities", methods=["GET", "POST"])
@login_required
def opportunities():
    user = current_user()
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()
        category = request.form.get("category", "Looking for Teammates").strip()
        skills_needed = request.form.get("skills_needed", "").strip()

        if not title or not description:
            flash("Title and description are required.", "danger")
            return redirect(url_for("opportunities"))

        db = get_db()
        cursor = db.execute(
            """
            INSERT INTO opportunities (title, description, category, skills_needed, posted_by_id)
            VALUES (?, ?, ?, ?, ?)
            """,
            (title, description, category, skills_needed, user["id"]),
        )
        db.commit()
        opportunity_id = cursor.lastrowid
        log_activity(
            user["id"],
            "opportunity_created",
            f"{display_name(user)} posted the opportunity '{title}'.",
            "opportunity",
            opportunity_id,
        )
        flash("Opportunity posted successfully.", "success")
        return redirect(url_for("opportunities"))

    search = request.args.get("q", "").strip()
    like_term = f"%{search}%"
    opportunity_rows = query_db(
        """
        SELECT
            o.*,
            IFNULL(NULLIF(u.name, ''), u.username) AS author_name
        FROM opportunities o
        JOIN users u ON u.id = o.posted_by_id
        WHERE (? = '' OR o.title LIKE ? OR o.description LIKE ? OR o.category LIKE ? OR o.skills_needed LIKE ?)
        ORDER BY o.created_at DESC
        """,
        (user["id"], search, like_term, like_term, like_term, like_term),
    )
    received_applications = query_db(
        """
        SELECT
            oa.*,
            o.title AS opportunity_title,
            u.name,
            u.username,
            u.skills,
            u.bio
        FROM opportunity_applications oa
        JOIN opportunities o ON o.id = oa.opportunity_id
        JOIN users u ON u.id = oa.applicant_id
        WHERE o.posted_by_id = ?
        ORDER BY oa.created_at DESC
        """,
        (user["id"],),
    )
    applications_by_opportunity = {}
    for application in received_applications:
        applications_by_opportunity.setdefault(application["opportunity_id"], []).append(application)

    return render_template(
        "opportunities.html",
        opportunities=opportunity_rows,
        search=search,
        applications_by_opportunity=applications_by_opportunity,
    )


@app.post("/opportunities/<int:opportunity_id>/apply")
@login_required
def apply_to_opportunity(opportunity_id: int):
    user = current_user()
    opportunity = query_db("SELECT * FROM opportunities WHERE id = ?", (opportunity_id,), one=True)
    if opportunity is None:
        abort(404)
    if opportunity["posted_by_id"] == user["id"]:
        flash("You cannot apply to your own opportunity.", "warning")
        return redirect(url_for("opportunities"))

    existing_application = query_db(
        "SELECT id FROM opportunity_applications WHERE opportunity_id = ? AND applicant_id = ?",
        (opportunity_id, user["id"]),
        one=True,
    )
    if existing_application:
        flash("You have already applied to this opportunity.", "warning")
        return redirect(url_for("opportunities"))

    message = request.form.get("message", "").strip()
    if len(message) < 10:
        flash("Please add a short application message so the opportunity owner understands your fit.", "danger")
        return redirect(url_for("opportunities"))

    db = get_db()
    db.execute(
        """
        INSERT INTO opportunity_applications (opportunity_id, applicant_id, message, status)
        VALUES (?, ?, ?, 'submitted')
        """,
        (opportunity_id, user["id"], message),
    )
    db.commit()
    flash("Application submitted successfully.", "success")
    return redirect(url_for("opportunities"))


@app.post("/opportunities/<int:opportunity_id>/apply")
@login_required
def apply_opportunity(opportunity_id: int):
    user = current_user()
    opportunity = query_db("SELECT * FROM opportunities WHERE id = ?", (opportunity_id,), one=True)
    if opportunity is None:
        abort(404)

    if opportunity["posted_by_id"] == user["id"]:
        flash("You posted this opportunity already.", "warning")
        return redirect(url_for("opportunities"))

    existing_application = query_db(
        "SELECT id FROM opportunity_applications WHERE opportunity_id = ? AND user_id = ?",
        (opportunity_id, user["id"]),
        one=True,
    )
    if existing_application:
        flash("You have already applied to this opportunity.", "warning")
        return redirect(url_for("opportunities"))

    db = get_db()
    db.execute(
        "INSERT INTO opportunity_applications (opportunity_id, user_id) VALUES (?, ?)",
        (opportunity_id, user["id"]),
    )
    db.commit()
    log_activity(
        user["id"],
        "opportunity_applied",
        f"{display_name(user)} applied to the opportunity '{opportunity['title']}'.",
        "opportunity",
        opportunity_id,
    )
    flash("Application submitted successfully.", "success")
    return redirect(url_for("opportunities"))


@app.route("/admin")
@admin_required
def admin_home():
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/dashboard")
@admin_required
def admin_dashboard():
    stats = {
        "users": query_db("SELECT COUNT(*) AS total FROM users", one=True)["total"],
        "projects": query_db("SELECT COUNT(*) AS total FROM projects", one=True)["total"],
        "opportunities": query_db("SELECT COUNT(*) AS total FROM opportunities", one=True)["total"],
        "applications": query_db("SELECT COUNT(*) AS total FROM opportunity_applications", one=True)["total"],
        "activities": query_db("SELECT COUNT(*) AS total FROM activities", one=True)["total"],
        "connections": query_db("SELECT COUNT(*) AS total FROM friend_requests WHERE status = 'accepted'", one=True)["total"],
    }
    users = query_db(
        """
        SELECT
            u.*,
            (SELECT COUNT(*) FROM projects p WHERE p.owner_id = u.id) AS project_count,
            (SELECT COUNT(*) FROM opportunities o WHERE o.posted_by_id = u.id) AS opportunity_count
        FROM users u
        ORDER BY u.created_at DESC
        """
    )
    projects = query_db(
        """
        SELECT
            p.*,
            IFNULL(NULLIF(u.name, ''), u.username) AS owner_name,
            (SELECT COUNT(*) FROM project_members pm WHERE pm.project_id = p.id) + 1 AS member_count
        FROM projects p
        JOIN users u ON u.id = p.owner_id
        ORDER BY p.created_at DESC
        LIMIT 10
        """
    )
    opportunities = query_db(
        """
        SELECT
            o.*,
            IFNULL(NULLIF(u.name, ''), u.username) AS author_name,
            (SELECT COUNT(*) FROM opportunity_applications oa WHERE oa.opportunity_id = o.id) AS application_count
        FROM opportunities o
        JOIN users u ON u.id = o.posted_by_id
        ORDER BY o.created_at DESC
        LIMIT 10
        """
    )
    activity = query_db(
        """
        SELECT
            a.*,
            IFNULL(NULLIF(u.name, ''), u.username) AS actor_name
        FROM activities a
        LEFT JOIN users u ON u.id = a.actor_id
        ORDER BY a.created_at DESC
        LIMIT 12
        """
    )
    return render_template(
        "admin/dashboard.html",
        stats=stats,
        users=users,
        projects=projects,
        opportunities=opportunities,
        activity=activity,
    )


@app.post("/admin/users/<int:user_id>/delete")
@admin_required
def admin_delete_user(user_id: int):
    admin_user = current_user()
    user = query_db("SELECT * FROM users WHERE id = ?", (user_id,), one=True)
    if user is None:
        abort(404)
    if user["id"] == admin_user["id"]:
        flash("You cannot delete the admin account you are currently using.", "danger")
        return redirect(url_for("admin_dashboard"))
    if user["role"] == "admin":
        flash("Deleting another admin is disabled in this MVP.", "danger")
        return redirect(url_for("admin_dashboard"))

    name = display_name(user)
    db = get_db()
    db.execute("DELETE FROM users WHERE id = ?", (user_id,))
    db.commit()
    log_activity(admin_user["id"], "admin_delete_user", f"Admin removed user '{name}' from the platform.")
    flash("User deleted successfully.", "success")
    return redirect(url_for("admin_dashboard"))


@app.post("/admin/projects/<int:project_id>/delete")
@admin_required
def admin_delete_project(project_id: int):
    admin_user = current_user()
    project = query_db("SELECT * FROM projects WHERE id = ?", (project_id,), one=True)
    if project is None:
        abort(404)

    db = get_db()
    db.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    db.commit()
    log_activity(admin_user["id"], "admin_delete_project", f"Admin archived the project '{project['title']}'.")
    flash("Project deleted successfully.", "success")
    return redirect(url_for("admin_dashboard"))


@app.post("/admin/opportunities/<int:opportunity_id>/delete")
@admin_required
def admin_delete_opportunity(opportunity_id: int):
    admin_user = current_user()
    opportunity = query_db("SELECT * FROM opportunities WHERE id = ?", (opportunity_id,), one=True)
    if opportunity is None:
        abort(404)

    db = get_db()
    db.execute("DELETE FROM opportunities WHERE id = ?", (opportunity_id,))
    db.commit()
    log_activity(admin_user["id"], "admin_delete_opportunity", f"Admin removed the opportunity '{opportunity['title']}'.")
    flash("Opportunity deleted successfully.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/assistant/chat", methods=["POST"])
def assistant_chat():
    payload = request.get_json(silent=True) or {}
    user_query = (payload.get("query") or "").strip()
    if not user_query:
        return jsonify({"error": "Please enter a question for the assistant."}), 400

    try:
        assistant_reply = generate_assistant_response(user_query, get_site_assistant_context())
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 500
    except requests.HTTPError as exc:
        error_detail = "The assistant service is unavailable right now. Please try again in a few moments."
        response = exc.response
        if response is not None:
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    error_msg = payload.get("error") or {}
                    if isinstance(error_msg, dict):
                        error_detail = error_msg.get("message", error_detail)
                    else:
                        error_detail = str(error_msg) or error_detail
            except ValueError:
                error_detail = response.text or error_detail
        return jsonify({"error": f"Gemini API error: {error_detail}"}), response.status_code if response is not None else 502
    except requests.RequestException:
        return jsonify(
            {
                "error": "The assistant service is unavailable right now. Please try again in a few moments."
            }
        ), 502

    return jsonify({"reply": assistant_reply})


@app.errorhandler(404)
def not_found(_error):
    return render_template("404.html"), 404


def bootstrap() -> None:
    with app.app_context():
        init_db()
        seed_data()


bootstrap()


if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=5000)
