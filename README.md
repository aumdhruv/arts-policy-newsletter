# Arts Policy Roundup

This is a free newsletter that rounds up arts and entertainment law and policy every two weeks. Every morning it pulls stories from court, government and news sources, removes duplicates, sorts them and drafts short summaries. The editor logs in to a website, checks each story, and builds the issue. Nothing goes out until the editor approves it. Each issue is emailed through Buttondown and appears on the public site 30 days after it is sent.

Everything runs on free plans: the website on Vercel, the database on Neon, the daily fetch on GitHub Actions, and email on Buttondown. Nobody needs to keep a computer on.

## How it works

1. **Fetch.** Every morning, GitHub runs `python run.py fetch` on its own servers. It reads every source in `sources.toml`: CourtListener opinion searches, the Federal Register (NEA, NEH, IMLS, Copyright Office, USCIS), Copyright Office and NEA news, Google News searches, Law360 and trade press feeds. A backup run is set for the afternoon. It does nothing if the morning one worked.
2. **Dedupe.** The same link seen twice is dropped. Headlines about the same news are folded into one story that lists every outlet's link, even when outlets word them differently: two headlines count as the same story when they share enough uncommon words (names, song titles, case names) within a few days. Court records and government notices are only joined by case name.
3. **Sort.** An open-source summarizer, Qwen3 4B Instruct (Apache 2.0 license), reads each new story and gives a section, a fit score from 0 to 3, a headline in sentence case, and a two or three sentence summary taken from the article text. Since most feeds give only a headline, it first reads up to six of the story's free articles (Google News links are traced back to the outlet), skipping pages that turn out to be a cookie notice or a list of other stories. If the summary only repeats the headline, it tries once more. Only stories with a real summary reach the queue; the rest stay hidden until more coverage gives it something to summarize. Off-topic stories go to the "Filtered out" tab, where they can still be rescued, except that anything about copyright, trademarks or royalties always stays in the queue.
4. **Edit.** The editor logs in at `/editor/` on the website, fixes headlines and summaries, changes sections, and approves, holds or rejects each story. Approved stories collect under "Next issue", where they can be reordered.
5. **Send.** "Save issue" records the issue and creates a draft in Buttondown. The editor reads the issue over and clicks "Send to all subscribers", or "Undo", which deletes the draft and puts the stories back.
6. **Publish.** The public home page lists every issue that was sent at least 30 days ago, each on its own page. "Post now" on the Sent page skips the wait.

Sorting takes about a minute a story including reading the articles, so each fetch stops after 45 minutes and leaves the rest for the next one. The summaries sometimes add a detail the source does not support, which is why every story is checked before it is approved.

## Setting it up

You need four free accounts: GitHub, Vercel, Neon (made through Vercel) and Buttondown. Make them under the editor's email if they will own it.

### 1. Put the code on GitHub

1. Create a GitHub account and a new repository. Make it public: on the free plans, public repositories get unlimited fetch time, and anyone you add can publish changes to the site. Nothing secret is kept in the code.
2. Upload everything in this folder except `models/`, `data/` and any `.env` file. GitHub Desktop is the easiest way; dragging the files onto the repository page also works.

### 2. Put the website on Vercel

1. Sign up at vercel.com with the GitHub account, on the free Hobby plan.
2. Click "Add New", then "Project", pick the repository and click "Deploy".
3. In the project, open "Storage", choose Neon (Postgres), and create a free database connected to the project. This adds `DATABASE_URL` to the project's settings on its own.
4. Under "Settings", then "Environment Variables", add:
   - `EDITOR_PASSWORD`: the password the editor will log in with.
   - `BUTTONDOWN_API_KEY`: from Buttondown, see step 4.
   - `GITHUB_TOKEN`: see step 3.
5. Redeploy (under "Deployments", the three dots on the latest one, then "Redeploy") so the new settings take effect.

The site is now live at the address Vercel shows, with the editor at `/editor/`. A custom domain can be added under "Settings", then "Domains".

### 3. Turn on the daily fetch

1. In the GitHub repository, open "Settings", then "Secrets and variables", then "Actions", and add a secret named `DATABASE_URL` with the same value Vercel has (copy it from Vercel's Environment Variables page).
2. Open the "Actions" tab, enable workflows if asked, pick "Fetch stories" and click "Run workflow" to do the first fetch now. After that it runs every morning.
3. Optional: to show a "Fetch new items" button in the editor, create a token: GitHub "Settings", "Developer settings", "Personal access tokens", "Fine-grained tokens". Give it access to this repository only, with "Actions" set to "Read and write". Put the token in Vercel as `GITHUB_TOKEN`.

GitHub pauses scheduled runs in a public repository after 60 days with no changes to it, and emails the owner first. The fetch saves a copy of each posted issue to `issues/`, which counts as a change, so this only comes up if no issue is posted for two months. To turn it back on, open "Actions", then "Fetch stories", and click "Enable workflow".

### 4. Set up email with Buttondown

1. Create a Buttondown account. The free plan covers the first 100 subscribers.
2. Put the Buttondown username in `config.toml` under `[email]` and upload the change to GitHub. The signup form on the site posts to it.
3. Copy the API key from Buttondown's settings into Vercel as `BUTTONDOWN_API_KEY`, then redeploy.
4. Turn off Buttondown's own public archive so issues only appear on your site after the delay.

## Routine for each issue

1. Open the editor and work through the queue. Check every headline and summary against its source before approving.
2. On send day, open "Next issue", reorder the stories, write the subject line and save.
3. Read the saved issue over and send it.

"Fetches" in the editor shows when the last fetches ran and what each one found.

## Paywalled sources

The fetch never logs in to or scrapes paywalled sites. Law360's headline feeds and Google News searches (which list the Wall Street Journal, the New York Times and others) give the headline and link, and readers with a subscription can read the article. A paywalled story reaches the queue only if a free outlet covered it too.

## Who is reading

Buttondown keeps the subscriber list and shows, for each issue, who received it, who opened it and which links were clicked. Apple Mail's privacy feature inflates opens, so clicks are the more reliable number.

## Running it on a computer instead

```powershell
pip install -r requirements-fetch.txt --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu
```

```powershell
python run.py fetch
```

```powershell
python run.py web
```

The site is then at http://localhost:5050 and the editor at http://localhost:5050/editor/. Without `DATABASE_URL` it keeps data in a local file, and without `EDITOR_PASSWORD` the editor needs no login. Settings go in a `.env` file; `.env.example` lists them.

## Files

| Path | What it is |
| --- | --- |
| `config.toml` | Name, description, sections, archive delay, time zone, summarizer |
| `sources.toml` | Feeds, searches and keywords |
| `constraints.txt` | Exact package versions the fetch installs |
| `tests/` | Checks to run before changing the code: `python -m pytest tests` |
| `newsletter/` | Fetching, duplicate detection, sorting, issue assembly, database |
| `issues/` | A copy of every issue posted on the site |
| `web/` | The public site and the editor |
| `app.py`, `vercel.json` | How Vercel runs the site |
| `.github/workflows/fetch.yml` | The daily fetch on GitHub |
