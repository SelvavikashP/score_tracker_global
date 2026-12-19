# Deploying to Render — MongoDB Atlas & Python Web Service

Follow these instructions to deploy **Global Platform Score Tracker** to [Render.com](https://render.com) with a persistent **MongoDB Atlas** database.

---

## Step 1: Create a Free MongoDB Atlas Database

Render's free web service filesystem is ephemeral, so you **must** configure `MONGODB_URI` for persistent storage in production.

1. Create or log in to [MongoDB Atlas](https://www.mongodb.com/atlas).
2. Create a free **M0** cluster.
3. Under **Database Access**, create a database user (save the username and password).
4. Under **Network Access**, allow access from `0.0.0.0/0` (required because Render free tier uses dynamic outbound IPs).
5. Click **Connect -> Drivers** and copy your connection string, e.g.:
   `mongodb+srv://<username>:<password>@<cluster>.mongodb.net/?retryWrites=true&w=majority`

---

## Step 2: Deploy on Render

### Option A: Blueprint Deployment (`render.yaml`)

1. Push this project to a GitHub or GitLab repository (`.gitignore` already excludes `.env` and `User_data/`).
2. Log in to [Render.com](https://render.com) -> click **New +** -> **Blueprint**.
3. Connect your repository. Render will detect [`render.yaml`](render.yaml) and prompt you for the required secrets:
   - `MONGODB_URI`: Paste your MongoDB Atlas connection string.
   - `INITIAL_ADMIN_PASSWORD`: Set a strong password (or `Asdf@1234` to match local defaults) for the single Super Admin (`selvavikashuser`).
   - `APP_BASE_URL`: Set to your Render service URL once assigned (e.g. `https://score-tracker-global.onrender.com`).
   - Optional SMTP settings (`SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`) for real email notifications.
4. Click **Apply** to build and launch.

### Option B: Manual Web Service Setup

1. In Render, click **New +** -> **Web Service** and connect your repository.
2. Configure the service:
   - **Runtime**: `Python 3`
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `gunicorn --workers=1 --threads=4 --bind=0.0.0.0:$PORT app:app`
   - **Plan**: `Free`
3. Add these Environment Variables under **Environment**:

| Key | Value / Purpose |
| :--- | :--- |
| `FLASK_ENV` | `production` |
| `SECRET_KEY` | Click **Generate** (random hex key) |
| `PYTHON_VERSION` | `3.12.0` |
| `MONGODB_URI` | Your MongoDB Atlas connection string |
| `MONGODB_DB` | `score_tracker` |
| `APP_BASE_URL` | Your Render URL (`https://<your-app>.onrender.com`) |
| `SESSION_COOKIE_SECURE` | `true` |
| `INITIAL_ADMIN_USERNAME` | `selvavikashuser` |
| `INITIAL_ADMIN_EMAIL` | `selvavikashuser@scoretracker.io` |
| `INITIAL_ADMIN_PASSWORD` | Strong password for the single Super Admin |
| `INITIAL_ADMIN_FULLNAME` | `Super Admin` |
| `DEFAULT_STAFF_PASSWORD` | Password for seeded Staff (`admin`) if different from default |
| `DEFAULT_SEED_STUDENT_PASSWORD` | Password for seeded Student (`student`) if different from default |
| `ALLOW_PUBLIC_STAFF_SIGNUP` | `false` (or `true` if staff can self-register) |

---

## Step 3: Post-Deployment Verification

1. Open your Render URL (`https://<your-app>.onrender.com`).
2. On first boot, the app creates MongoDB indexes (`init_indexes`) and seeds the single Super Admin (`selvavikashuser`), default Staff (`admin`), and default Student (`student`) if not already present.
3. Log in to verify:
   - **Super Admin** (`/admin/dashboard`): `selvavikashuser`
   - **Staff** (`/staff/dashboard`): `admin`
   - **Student** (`/student/dashboard`): `student`
4. Verify `/health` returns `200 OK` with MongoDB connectivity confirmed.
