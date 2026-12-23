# Physical AI booth updater

This fills the booths of the Physical AI exhibition hall in Gather (space `TAICA 115-PhysicalAI-1`) from the answers to the project submission form. You run one command; it reads the form, checks each group's links and updates the hall.

## Setup (once)

1. Install Python 3.10 or newer from https://www.python.org/downloads/. On Windows, tick "Add python.exe to PATH" in the installer.
2. Download this repository (green "Code" button, then "Download ZIP") and unzip it.
3. In the folder, copy `.env.example` to a new file named `.env` and fill in its two lines. You get both values privately; they are not in this repository.
4. Open a terminal in the folder. On Windows: open the folder in File Explorer, type `cmd` in the address bar and press Enter. On a Mac: open Terminal, type `cd `, drag the folder into the window and press Enter.
5. Test it:

   ```
   python refill.py --dry-run
   ```

   It should end with "Dry run: nothing was uploaded" or "Nothing to change in Gather". On Windows, if `python` is not found, type `py` instead.

## Updating the booths

Run this whenever new answers come in:

```
python refill.py
```

It downloads the form's answers, checks every PDF and YouTube link, fills the booths and uploads the hall to Gather. The link check takes a few seconds per group. Running it again when nothing is new changes nothing, so it is safe to run at any time. To see what it would do without uploading, add `--dry-run`.

At the end it lists the new groups with their booth numbers, the groups that moved to another booth, and the links that cannot be shown.

## How booths are filled

The hall has 74 booths, numbered on each booth's stage. Groups take them in order of group number; groups from different schools with the same number go in alphabetical order of school abbreviation. So a group that submits late with a low number moves every later group one booth on. That is expected.

Each booth gets the group's video on the TV, its PDF on the whiteboard and a label with the school and group number. If the group gave an interactive-project link, a computer next to the booth opens it. The information desk at the entrance lists every group by school, with its booth number. If a group answers the form twice, the latest answer counts.

Changes made by hand in Gather's Mapmaker are kept, except on the booths: they are rebuilt from the form on every run.

## When something is wrong

A booth shows "uploaded the wrong file to the submission form". The group's PDF or video cannot be opened by visitors: the file is not shared with "anyone with the link", it is a zip, a Dropbox folder or a private video. Ask the group to fix the sharing or to edit their form answer with a working link, then run `python refill.py` again.

A group emails you a working link. Open `semesters/115-1/links.csv` (Excel or a text editor), find the group's row, paste the link into the `pdf_override` or `video_override` column, save, and run again. The link stays until the group changes that link in the form.

A group is missing or in the wrong booth. Check its course, school and group number in the response sheet. Groups can edit their own answer; run again afterwards. An answer whose group number is not a number gets no booth and is listed at the end of the run.

More than 74 groups. The extra groups are listed as "does not fit" and get no booth. Adding booths means redrawing the hall, which this folder cannot do.

"Missing GATHER_API_KEY" or "Missing RESPONSES_CSV_URL": the `.env` file is missing, misnamed or has an empty line. "HTTP 401" or "HTTP 403": the Gather key is wrong, or its account has no builder rights on the space.

An update went wrong. This puts the hall back as it was before the last upload:

```
python refill.py --undo
```

The next normal run fills the booths from the form again, so fix the cause first.

## Files

- `refill.py`: the command you run.
- `gather.py`: downloads and uploads the hall through Gather's API.
- `tools/check_links.py`: opens each PDF and YouTube link the way a visitor would and writes `links.csv`.
- `tools/fill_booths.py`: puts each group in its booth.
- `tools/hall_map.py`: room names for the information desk.
- `semesters/115-1/`: the hall's settings and booth positions. `responses.csv`, `links.csv` and `assignments.csv` (which group is in which booth) are written there on each run and are not uploaded to GitHub, because they hold students' answers.
- `backups/`: the hall as it was before each upload, made on your computer.
