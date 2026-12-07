# Samadhan AI — Frontend Portal

An official, responsive Government Portal interface for the **Samadhan AI** Multi-Agent Civic Grievance Resolution Platform. Built with React 19, TypeScript, Vite, Tailwind CSS, and Leaflet.

---

## 🚀 Quick Start

### 1. Install Dependencies
```bash
cd frontend
npm install
```

### 2. Run the Development Server
```bash
npm run dev
```
The app will be running at `http://localhost:5173`.

---

## ⚡ Backend Integration & Proxy

The development server includes a built-in proxy in `vite.config.ts`:
- `/api` → `http://localhost:8000` (FastAPI backend)
- `/health` → `http://localhost:8000`

### Zero CORS Issues
Requests from the frontend are proxied directly to FastAPI, avoiding all browser CORS restrictions in development.

---

## 🛠 Features

1. **Online Grievance Registration Form (`/lodge`)**:
   - Photographic evidence capture/upload with camera support and `< 10 MB` validation.
   - 1-click **Auto-Detect GPS Location** (`navigator.geolocation`) with reverse-geocoding.
   - Interactive **OpenStreetMap / Leaflet** map pin (100% free, zero API keys required).
   - Character-counted narrative description.
   - Multipart form submission directly to `POST /api/v1/complaints`.

2. **Grievance Status Details & ATR (`/status`)**:
   - Official 2-column municipal summary table.
   - Live polling for **Agent 1 (AI Complaint Analyst)** assessment findings.
   - Official **Action Taken Report (ATR) / Audit History** table.
   - **Citizen Resolution Verification** strip with 48-hour confirm/dispute actions.

3. **Anonymous Complaint Tracking (`/history`)**:
   - Enter the complaint reference and one-time access secret to open only that complaint.
   - The secret is held only in React memory during the page session and is sent in a request header; it is not written to browser storage or a URL.

4. **Staff workspace (`/staff`)**:
   - Supabase Auth email/password sign-in; only capability-authorized queues are shown.
   - Agent 1 review with protected image retrieval and recorded reasoned dispositions.
   - Agent 2 routing review, active-reference selection and staff-authorized assignment.
   - Officer worklist and resolution-proof upload; Independent Reviewer queue, proof access and decision; recipient-scoped notification inbox.

5. **Authentication and API configuration**:
   - Copy `frontend/.env.example` to `.env.local` and set `VITE_SUPABASE_URL` and the public Supabase anon/publishable key. Never put a service-role key in browser configuration.
   - Staff permissions and scopes are reloaded by the backend from Samadhan's PostgreSQL records; frontend navigation is not an authorization boundary.
   - Access sessions are held in memory and are not persisted in browser storage; refreshing requires another sign-in.
   - No mock mode or role switch grants staff access. Citizen anonymous submission and secret-based tracking remain available without sign-in.
