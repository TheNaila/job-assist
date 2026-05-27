# job-assist

Job Assist is a small browser-based agent for saving job descriptions to
OneDrive while you apply from either a laptop or a phone.

The agent runs a local web page where you can paste a job-posting URL, or paste
the description directly when a job board blocks automated downloads. It saves a
markdown copy to OneDrive through Microsoft Graph.

## What it does

- Downloads readable text from a job-posting URL.
- Accepts pasted job descriptions or notes as a fallback.
- Saves a timestamped `.md` file to a OneDrive folder.
- Uses Microsoft device-code sign-in, so authorization can be completed from a
  phone or laptop.
- Uses only Python's standard library.

## Setup

1. Create a Microsoft Entra app registration for a public client:
   - Go to the Microsoft Entra admin center.
   - Create an app registration.
   - Add a mobile/desktop redirect URI such as
     `https://login.microsoftonline.com/common/oauth2/nativeclient`.
   - Enable public client flows for the app.
   - Add delegated Microsoft Graph permission `Files.ReadWrite`.
2. Export the app's client ID:

   ```bash
   export JOB_ASSIST_MS_CLIENT_ID="your-client-id"
   ```

3. Optional configuration:

   ```bash
   export JOB_ASSIST_MS_TENANT="common"
   export JOB_ASSIST_ONEDRIVE_FOLDER="Job Applications"
   export JOB_ASSIST_HOST="127.0.0.1"
   export JOB_ASSIST_PORT="8765"
   ```

   To open the agent from a phone on the same network, bind to all interfaces:

   ```bash
   export JOB_ASSIST_HOST="0.0.0.0"
   ```

## Run

```bash
python3 -m job_assist_agent.web
```

Open `http://127.0.0.1:8765` on your laptop. If you used
`JOB_ASSIST_HOST=0.0.0.0`, open `http://<your-computer-ip>:8765` from your
phone.

The first time you use it, choose **Connect OneDrive** and complete the Microsoft
device login. The access token is stored at `~/.job_assist/token.json` by
default.

## Test

```bash
python3 -m unittest discover -s tests
```
