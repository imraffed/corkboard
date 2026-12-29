# Corkboard

An endless cork board for notes, links and photos, tied together with red string.
Sign in with Google, keep as many boards as you like, and switch between them.

- **Live site:** a static page on GitHub Pages, with [Supabase](https://supabase.com) (free plan)
  for Google sign-in, the boards database, private photo storage and the link-thumbnail fetcher.
- **On your own computer:** `server.py` runs the same page with boards saved to a local folder
  (no sign-in). Handy for trying changes before you push them.

Everyone who signs in gets their own private boards. The database rules only ever return a
person's own boards, and photos sit in a private bucket that is shown through signed links that expire after a week.

## Put it online

You need a GitHub account and a free Supabase account. It takes about 20 minutes.

### 1. Create the Supabase project

Create a new project at [supabase.com/dashboard](https://supabase.com/dashboard). Pick any name
and region, and save the database password somewhere safe (the corkboard doesn't use it).

### 2. Set up the database and photo storage

In the project, open **SQL Editor**, start a new query, paste all of
[`supabase/schema.sql`](supabase/schema.sql), and click **Run**. It creates:

- the `boards` table, with rules so each person only reaches their own boards
- a private `corkboard` storage bucket for photos and link thumbnails, with the same rule

You can run it again later; it only adds what's missing.

### 3. Add the link-thumbnail function

Open **Edge Functions** → **Deploy a new function** → **Via Editor**. Name it exactly
`link-preview`, replace the sample code with all of
[`supabase/functions/link-preview/index.ts`](supabase/functions/link-preview/index.ts),
and click **Deploy function**.

### 4. Turn on Google sign-in

Follow Supabase's guide, [Login with Google](https://supabase.com/docs/guides/auth/social-login/auth-google).
In short:

1. In Google Cloud, create an OAuth client of type **Web application**.
   - **Authorized JavaScript origins:** `https://<your-github-username>.github.io`
     (plus `http://localhost:8787` if you'll test locally)
   - **Authorized redirect URIs:** the callback URL shown on Supabase's Google provider page
     (it looks like `https://<project-ref>.supabase.co/auth/v1/callback`)
2. Paste the Google **Client ID** and **Client Secret** into Supabase's Google provider page and
   enable it. The secret stays inside Supabase; it never goes in this repo.
3. So that **anyone** with a Google account can sign in, open the **Audience** page of Google Auth
   Platform and click **Publish app**. While the app is in "Testing", Google can limit sign-in to the
   test users you list there ([Google's page on this](https://support.google.com/cloud/answer/15549945)).
   If you add a logo or app name to the consent screen, Google may ask to verify your brand first;
   without one, people see your Supabase address on Google's sign-in screen.
4. Optional: turn off the Email provider in Supabase so Google is the only way in.

### 5. Tell Supabase where the site lives

In Supabase, open **Authentication → URL Configuration**:

- **Site URL:** `https://<your-github-username>.github.io/<repo-name>/`
- **Redirect URLs:** add the same address (and `http://localhost:8787/` for local testing).

### 6. Fill in config.js

In Supabase, open **Project Settings → API Keys** and copy the **Project URL** and the
**publishable** key (or the legacy **anon** key) into [`config.js`](config.js). Both are meant to be public.
Never put the secret or service_role key in this repo.

### 7. Publish on GitHub Pages

1. Create a GitHub repository and push these files (the `.gitignore` keeps your local `data/` folder out).
2. In the repository, open **Settings → Pages**, choose **Deploy from a branch**, branch `main`, folder `/ (root)`, and save.
3. After a minute the site is at `https://<your-github-username>.github.io/<repo-name>/`.

### Good to know

- **Free plan pauses:** Supabase pauses free projects after 1 week without use. Resume it
  from the dashboard and everything is still there.
- **If link thumbnails never appear** and the board shows "Couldn't fetch the link preview":
  check that the function is deployed and named exactly `link-preview`, and look at its **Logs**
  tab in the dashboard. If it says the sign-in token was refused, turn off the function's JWT
  verification setting; the function checks the sign-in itself.
- **Deleted boards** are hidden, not erased. To bring one back, open **Table Editor → boards**
  and clear its `deleted_at`.
- **Some sites block previews.** News sites often answer automated requests with a bot check, so
  their cards show the site name instead of a picture. Double-click the title to type your own,
  or drop a picture onto the card.
- **Limits:** photos up to 15 MB each (they're shrunk to 1800 px before upload). The free plan
  includes 1 GB of file storage and a 500 MB database.
- **Closing the tab** right after an edit: the page hands its last save to the browser on the way
  out, so it normally still lands. Browsers only allow that for small saves (about 64 KB), so on a
  very large board wait for the dot in the top-right to turn green.
- **Two tabs or devices:** where you are looking (pan and zoom) is remembered per browser and no
  longer counts as a change. When you come back to a tab, it loads anything saved elsewhere. If both
  copies were edited, the second one to save is told, and can keep its version as a separate board.
- **After changing `supabase/functions/link-preview/index.ts`**, deploy it again: open the function
  in the dashboard, **Code** tab, paste the file, **Deploy updates**.

## Run it on your computer

Leave `config.js` empty, then double-click **Open Corkboard.command** (or run `python3 server.py`).
It opens http://localhost:8787. Boards are saved in `data/boards/`, photos in `data/uploads/`,
a backup copy of each board every 15 minutes in `data/backups/`, and deleted boards go to `data/trash/`.

Boards made locally stay on your computer; they don't move to the live site.

## Using the board

Press **?** on the board for the full list. The basics:

- Click the board name (top-left) or press **B** to switch boards, make a new one, rename or delete
- Drag empty cork to move, pinch or ⌘ + scroll to zoom, **F** to fit everything
- Double-click the cork for a note; paste (⌘V) a link or image anywhere
- Drag any item's corner to scale the whole thing; **A− / A+** change just its text (notes, links, photo
  captions and string labels), with no upper limit. Click the number between them to type a size
- Items keep their layer, so things can pile up. **[** and **]** move the selection down or up a layer
  (with Shift, all the way). Click the same spot again to reach what's underneath
- **T** opens Presentation: add stops, then Present glides from one to the next, or Export video saves it as a file. **E** saves a PNG
- Drag from a pin onto another item to tie red string. String fades where it crosses an item so the
  item stays readable; click a string to see all of it
- **/** to search, **⌘Z** to undo

## Files

| File | What it is |
| --- | --- |
| `index.html` | The whole app: the board, sign-in, the board list |
| `favicon-32.png`, `favicon-192.png`, `apple-touch-icon.png` | The tab icon |
| `config.js` | Your Supabase project address and public key |
| `supabase/schema.sql` | Database table, storage bucket and access rules |
| `supabase/functions/link-preview/index.ts` | Fetches link titles and thumbnails |
| `server.py`, `Open Corkboard.command` | Local test server |
