<h1 align="center">
  <img src="frontend/public/favicon.svg" width="36" alt=""> MediConnect
</h1>

<p align="center">
  Compare doctors, fees and available times, Book a clinic visit or a video consultation.
</p>

<p align="center">
  <a href="#booking-a-visit">Booking a visit</a> ·
  <a href="#tech-stack">Tech stack</a> ·
  <a href="#website-architecture">Website</a> ·
  <a href="#database-architecture">Database</a> ·
  <a href="#run-a-fresh-clone-locally">Local setup</a> ·
  <a href="#project-team">Project team member</a>
</p>

![MediConnect home page with the Doctor finder open beside the specialty and city search](docs/doctor-finder.png)

## Booking a visit

1. **Find a doctor.** Search by specialty and city, then filter by date, visit type and maximum fee.
2. **Pick a time.** Compare fees and patient reviews, open a doctor's profile and choose an available time.
3. **Confirm your visit.** Sign in, complete verification if prompted and pay through Razorpay.

**Need help finding a doctor?** Select this button to open the Doctor finder. It asks a few questions, suggests a specialty and shows the earliest appointments first. It cannot diagnose conditions or assess emergencies.

**Booking for someone else?** Open **Urgent appointments** to see times in the next 24 hours. Guest bookings require a verified patient account and a code sent to the guest's email.

## After sign-in

| Who | Where to go | What you can do |
| --- | --- | --- |
| Patients | **My appointments** | Join a video visit, cancel a booking, track a refund or review a completed visit. |
| Doctors | **My practice** | Update your profile and fees, add available times and manage patient visits. |
| Administrators | **Admin panel** | Review doctor applications, manage accounts and check bookings and payments. |

## Tech stack

| Area | Technologies |
| --- | --- |
| Website | React 19, TypeScript, React Router, Vite 6 |
| Backend | Python 3.13, FastAPI, Uvicorn |
| Database | MongoDB Atlas, PyMongo |
| Payments and email | Razorpay, Resend or SMTP |
| Video visits | Jitsi Meet or Google Meet via Google Calendar |
| Optional prescription transcription | Gemini API or Vertex AI |
| Testing | pytest, Mongomock, Node.js test runner |
| Deployment | Docker on Render |

## Website architecture

The React app runs in the browser. FastAPI handles sign-in, doctor searches, bookings and payment verification. The Doctor finder matches specialties in the browser.

```mermaid
flowchart LR
    Web["MediConnect<br/>React in the browser"] -->|"/api/v1"| API["FastAPI<br/>Python"]
    Web -->|Checkout| Pay["Razorpay"]
    API <-->|Payments and refunds| Pay
    API -->|PyMongo| DB[("MongoDB")]
    API -->|Email| Mail["Resend or SMTP"]
    API -->|Create Meet links| Calendar["Google Calendar"]
    Web -->|Join a visit| Video["Jitsi or Google Meet"]
    API -->|Optional transcription| AI["Gemini API or Vertex AI"]
    classDef main fill:#106b62,stroke:#08554d,color:#fff
    class Web,API main
```

**Locally**, Vite serves the site on port `5173` and forwards `/api` requests to FastAPI on port `8000`. **On Render**, FastAPI serves the built MediConnect and LuMIAQ sites alongside the API.

## Database architecture

Each appointment links **one doctor**, **one time slot** and **either a registered patient or a guest**. A slot keeps its booking history after cancellations or expired holds. Only one booking can hold or reserve it at a time.

```mermaid
---
config:
  er:
    nodeSpacing: 48
    rankSpacing: 72
---
erDiagram
    direction LR
    users ||--o| doctorprofiles : "has"
    doctorprofiles ||--o{ slots : "offers"
    doctorprofiles ||--o{ appointments : "provides care"
    slots ||--o{ appointments : "history"
    users |o--o{ appointments : "patient"
    guestpatients |o--o{ appointments : "guest"
    appointments ||--o| paymentattempts : "checkout"
    appointments ||--o{ refunds : "refunds"
    appointments ||--o| videomeetings : "Google Meet"
    appointments ||--o| prescriptions : "attachment"
    appointments ||--o| reviews : "feedback"
```

The app checks references between MongoDB documents. See the [database guide](docs/DATABASE.md#relationships) for account, verification and notification records, or the [schema](backend/app/database_schema.py) for exact fields and rules.

## Run a fresh clone locally

You'll need **Git**, **Python 3.13**, **Node.js 22** and **pnpm 11**. Bookings require **MongoDB Atlas** or a MongoDB replica set.

### 1. Connect the database

```sh
git clone https://github.com/harsh001-debug/MediConnect.git
cd MediConnect
```

Copy [`backend/.env.example`](backend/.env.example) to `backend/.env` and set `MONGODB_URI` to your development database connection string. Keep this file private and use fictional patient data.

### 2. Start the backend

Create a Python environment. On macOS and Linux, use `python3` if `python` is unavailable.

```sh
cd backend
python -m venv .venv
```

Activate it with `.\.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` on macOS and Linux. Then install the dependencies and start the server.

```sh
python -m pip install -r requirements-dev.txt
python -m uvicorn app.main:app --reload
```

Check the [database connection](http://localhost:8000/api/v1/health) or browse the [API documentation](http://localhost:8000/docs).

### 3. Start the website

Open a second terminal in the `MediConnect` folder.

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm dev
```

Visit [localhost:5173](http://localhost:5173). Select **Open LuMIAQ** to explore the bundled [product review app](LuMIAQ/).

<details>
<summary><strong>Empty directory? Add three demo doctors</strong></summary>

In `backend/.env`, set `SEED_DEMO_DATA=1` and `SEED_DOCTOR_PASSWORD`. For patient and admin accounts, also set `SEED_PATIENT_PASSWORD` and `SEED_ADMIN_PASSWORD`. Use at least eight characters per password.

Stop the backend with Ctrl+C, run `python seed.py` in the same terminal and restart the backend. Search for **Dermatology** in **Mumbai** to see six days of sample appointments.

</details>

For a full booking test, configure [email verification](docs/INTEGRATIONS.md#email-verification) and [Razorpay Test Mode](docs/INTEGRATIONS.md#checkout-refunds-and-video-visits). To host the site, follow the [Render deployment guide](docs/INTEGRATIONS.md#hosted-preview).

## Project team

**Ayush Bhuwalka** · **Anurag Bhardwaj** · **Harsh Kumar Tiwari** · **Aman Kumar** · **Ankit Kumar**
