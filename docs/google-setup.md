# Connect Ezra to Google (one time, about 10 minutes)

Ezra reads and edits your Google Drive, Docs and Sheets, and reads and books Google Calendar
events, through its own small Google server (`ezra-google`). It uses Google's normal APIs, so a
regular Gmail account works. You do this once; afterwards Ezra refreshes its access by itself.

Nothing secret ever goes into the repo: the sign-in lives in `.ezra/google/` (gitignored,
readable only by you).

## What Ezra may do once connected (decision D-020, D-009)

| Kind | Examples | What happens |
|---|---|---|
| Look | search Drive, read a Doc or Sheet, list events | runs freely |
| Change your own things | write to a Doc, add rows, book an event with no guests | Guardian checks the plan first, then Ezra does it and tells you |
| Involve other people, or delete | an event with guests, deleting an event | Ezra asks you first, every time |

Ezra only sees Drive files you open with it or files it created (`drive.file`), plus read-only
search across Drive (`drive.readonly`).

## Step 1. Make a Google Cloud project (2 minutes)

1. Go to https://console.cloud.google.com and sign in with the Google account Ezra should use.
2. Top bar, project picker, **New project**. Name it `Ezra`. Create, then select it.

## Step 2. Turn on the four APIs (2 minutes)

Menu **APIs & Services → Library**. Search for each and press **Enable**:
Google Drive API, Google Docs API, Google Sheets API, Google Calendar API.

## Step 3. Set up the sign-in screen (3 minutes)

Menu **Google Auth Platform** (older consoles: **APIs & Services → OAuth consent screen**).

1. **Branding:** app name `Ezra`, your email as support and developer contact. Save.
2. **Audience:** user type **External**. Under test users, add your own Google address.
3. Recommended: on **Audience**, press **Publish app** (status "In production"). While the
   app is in "Testing", Google makes the sign-in expire every 7 days. Publishing for yourself
   needs no review; Google will just show an "unverified app" warning when you sign in.

## Step 4. Make the Desktop client (1 minute)

**Google Auth Platform → Clients → Create client** (older: **Credentials → Create
credentials → OAuth client ID**). Application type **Desktop app**, name `Ezra on my Mac`.
Create, then **Download JSON**. It lands in `~/Downloads` as `client_secret_….json`.

## Step 5. Connect Ezra (1 minute)

In Terminal:

```
cd ~/Ezra/core
.venv/bin/ezra google connect --client-file ~/Downloads/client_secret_*.json
```

Your browser opens. Pick your account. If you see "Google hasn't verified this app", press
**Advanced → Go to Ezra (unsafe)**: it's your own app. Tick every box and **Continue**. The tab
then says "Ezra is connected to Google".

You can delete the downloaded JSON afterwards; Ezra keeps its own copy in `.ezra/google/`.

## Step 6. Check it

```
.venv/bin/ezra google status
.venv/bin/ezra ask "what is on my calendar tomorrow?"
```

`status` lists each setup step and the access granted. The `ask` is one small model call
(a few cents at most).

## Turning it off

`ezra google disconnect` deletes the saved sign-in and Google is off again. To remove Ezra's
access on Google's side too: https://myaccount.google.com/permissions → Ezra → Remove access.
