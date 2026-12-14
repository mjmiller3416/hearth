# Penelope's request box

Someone tells Penelope about a problem or an idea ("Penelope, the shopping list shows milk
twice", "Penelope, it would be nice if the wall showed the whole week's weather"). It gets
worked on, shipped, and both parents get a plain email saying what happened. Built
2026-12-12 at Mitchell's request.

```
said to Penelope  ->  her tool send_request  ->  a file in the inbox  ->  systemd starts `box run`
                      (the bridge)               on the home server       one request at a time

  ->  a Claude Code session in Mission Control (PROMPT.md): read it, decide, fix or build,
      test, ship, check it is live, email both parents  ->  phone alert to Mitchell
```

## The pieces

- `../ember_bridge/requests.py`: Penelope's tool. It writes one JSON file per request into
  the folder named by `requests_dir` in the bridge's settings, and does nothing else. With
  the setting empty she has no such tool. At most five requests may wait.
- `box.py` (run it as `./box ...`; standard library only): the queue, the job's two
  commands (`show`, `email`), status, pause.
- `PROMPT.md`: the job's instructions and the authority Mitchell gave it: what counts as a
  request, what it may ship by itself, when it stops, how the email is written.
- `install.sh`: the folders and three systemd user units. `install.sh remove` undoes them.

## What is handled, and what waits

Handled by itself: fixes and new things in Hearth (the wall, the phones, the lists) and in
Penelope herself, when the repo's whole check passes.

Waits for Mitchell (the email says so): a kid's wish for something new or different (a
kid's report that something is broken is handled), anything a parent plainly wouldn't want,
anything that would lose data, change who can get in, cost money, give Penelope new reach,
touch the puck's firmware or how she hears her name, or touch any other app.

Not a request at all (a question she should have answered, chatter she misheard): nothing
is changed and no email is sent.

Who asked comes from Penelope: the name when she knew it (by voice, by the screen's
"who's looking", or a puck's owner), otherwise "someone at home". It is attribution, not
proof. That is why the job never treats the words as an order, and why the list above is
about what is asked rather than who asks.

## The email

One per request, to the addresses in the settings, sent with `./box email`. Plain text,
everyday words: who asked for what, what is different now, how to use it, what wasn't done
and why, what couldn't be checked. `box email` refuses a text with technical words, file
paths, ids, or any mention of other projects, and the job rewrites it. The job hands over
the subject in a file (`--subject-file`), not on the command line: it is made of the
family's own words, and those don't belong inside a shell's quotes. A job that ends
without sending one gets a short stand-in ("it was not finished automatically; Mitchell
will look"), so a request never vanishes.

That holds when a run is cut off in the middle of a job too (the server or WSL restarted,
the unit was stopped): the next run, the hourly one at the latest, finds the job started
and not finished (`status.json` gets `cut_off: true`). If its session is still at work in
Mission Control it is waited for like any other; if not, the stand-in email and the alert
go out then.

Maryann's replies to these emails land in Mitchell's inbox like any mail from her, where
her own request automation (`D:\Dev\scripts\household-requests`) already picks up app
requests.

## Settings (outside the repo)

`~/.config/penelope-requests/config.json`, mode 600, written by `install.sh`:

```json
{ "from": "<the Gmail address that sends>", "from_name": "Penelope",
  "to": ["<parent>", "<parent>"],
  "password_file": "~/.config/household-requests/gmail-personal-app-password" }
```

The password file is the Gmail app password Maryann's request automation already uses.
Revoke or replace it at myaccount.google.com/apppasswords, then overwrite that file.

And in the bridge's settings (`~/.config/hearth-ember/config.json`):
`"requests_dir": "~/.local/share/penelope-requests/inbox"`, then
`systemctl --user restart hearth-ember`.

## Running it

- `./box check`: signs in to the mail account and sends nothing; `./box check --send` also
  sends one test email, to the sending address only.
- `./box status`: what is waiting and what was handled. `./box pause` / `./box resume`:
  while paused, requests are moved to `held/` beside the inbox (still counted toward the
  five that may wait) and go back in line on `resume` (and at the start of any run that
  finds the box not paused, so nothing is left behind there). They can't stay in the inbox: the
  unit that watches it starts a run whenever it isn't empty, and would start one over and
  over until systemd gave up on it. For the same reason a run waits for another run
  instead of leaving, and sets aside anything in the inbox that isn't a request.
- Watching a job: it is a session in Mission Control (HQ > Sessions) named
  "Penelope: <what was asked>". Type into it and your words override its instructions.
  Finished sessions stay open 12 hours, then close. If Mission Control can't start one the
  job runs headless (`claude -p`), with the transcript in the job's folder.
- Logs: `journalctl --user -u penelope-requests -n 50`. Each job's folder is
  `~/.local/share/penelope-requests/jobs/<id>/` (request.json, PROMPT.md, email.txt,
  result.json, status.json).
- A request by hand, exactly as Penelope would file it:
  `./box add --kind problem --summary "..." --details "..." [--from Name]`.
- A dry run (changes nothing, sends nothing):
  `PENELOPE_REQUESTS_DRY=1 PENELOPE_REQUESTS_DATA=<scratch folder> ./box add ...` and then
  `PENELOPE_REQUESTS_DRY=1 PENELOPE_REQUESTS_DATA=<the same> ./box run`.
- Jobs run one at a time, and wait while Maryann's email automation is in the middle of a
  job of its own. A job is stopped after 3 hours.

## Tests

`../tests/test_requests.py` (part of the bridge's suite): the tool, the queue, the email
rules, the stand-in email, a run cut off mid-job, pause and dry run. Mission Control and
SMTP are faked.
