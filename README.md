# School Lunch → ICS

Scrapes the Independence Elementary (Keller ISD) K-4 lunch menu from
[FD MealPlanner](https://www.fdmealplanner.com/pages/calendar/?tenantId=3&accountId=705&locationId=2762&mealPeriodId=2)
and publishes it as a subscribable calendar.

- One all-day event per school day: `Lunch: <entrées>`, with the full menu (entrées, sides, drinks) in the description.
- Closed days (holidays, breaks) are skipped.
- Entrées served every day (e.g. the daily Turkey & Cheese sandwich) are left out of the title but kept in the description.
- Each run reads the current month and the next one; past days are kept for 120 days.
- Event UIDs are stable per date, so menu changes update events instead of creating duplicates.

## How it works

The site is a JavaScript app, so `lunch_scraper.py` opens the public page in headless Chromium (Playwright),
chooses the configured menu in the site's "Change menu" picker, clicks to the next month, and records the
menu data the page loads. That data is merged into `data/menus.json`, and `docs/lunch.ics` is regenerated.

A GitHub Actions workflow (`.github/workflows/scrape.yml`) runs it every Sunday morning (Central time) and commits only when something changed.
To refresh sooner, run **Update lunch calendar** by hand from the Actions tab.

## Setup

1. Push this folder to a new GitHub repository.
2. **Settings → Pages**: Source = *Deploy from a branch*, Branch = `main`, folder = `/docs`.
3. **Actions** tab: enable workflows if prompted, then run **Update lunch calendar** once by hand.
4. Subscribe to `https://<your-user>.github.io/<repo>/lunch.ics`:
   - **Google Calendar**: Other calendars → **+** → *From URL*.
   - **Apple Calendar**: File → *New Calendar Subscription*. On iPhone: Settings → Calendar → Accounts → Add Subscribed Calendar.
   - **Outlook**: Add calendar → *Subscribe from web*.

Google Calendar refreshes subscribed calendars on its own schedule (often every 12–24 hours).

> GitHub pauses scheduled workflows in repositories with no activity for 60 days. If the menu doesn't change
> for a long stretch (summer), re-enable the workflow from the Actions tab.

## Configuration (`config.json`)

| Key | Meaning |
| --- | --- |
| `url` | FD MealPlanner calendar link for the school and meal period (`mealPeriodId=2` is lunch, `1` is breakfast). |
| `menu_match` | Text matched against the menu picker rows, e.g. `Grade range K-4` or `Grade range PreK-PreK`. |
| `months` | How many months to read, starting with the current one. |
| `hide_categories` | Categories left out of the description (default: `Condiment`). |
| `calendar_name`, `title_prefix`, `timezone` | Display settings. |
| `uid_namespace` | Change this if you publish more than one calendar, so event IDs don't collide. |

## Running locally

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m playwright install --with-deps chromium
python lunch_scraper.py --debug
```
