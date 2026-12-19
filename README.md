# Reclub Records

Parse a Reclub meet page into one CSV per game session. Each confirmed player is written on their own row.

## Requirements

Python 3.9 or later. The parser uses only the standard library.

## Usage

```bash
python3 parse_meet.py https://reclub.co/m/5REP8G
python3 parse_meet.py URL [URL ...] --output-dir output
python3 parse_meet.py --from-csv games.csv
```

Private meets need the access token from the page URL:

```bash
python3 parse_meet.py "https://reclub.co/m/HSCDNJ?at=H9E7AZYS"
```

`--from-csv` reads a `Game URL` column. Other columns are ignored, blank rows are skipped, and a repeated URL is parsed once. A generated CSV can be reused, including private meets, because Game URL keeps the `?at=` token.

CSV files are written to `output/`.

## CSV columns

| Column | Meaning |
| --- | --- |
| Day | `Mon`, `Tues`, `Wed`, `Thurs`, `Fri`, `Sat`, or `Sun` |
| Date | `YYYY-MM-DD` |
| Time | Taken from the title, for example `2-5pm` |
| Location | Venue name |
| Type | `Fun Sesh`, `Training`, or `Friendly match` from the title. Defaults to `Fun Sesh` |
| Total amount | Session total |
| Confirmed players | Number of players who joined |
| Shared fee | Amount each confirmed player owes |
| Player | Player name. A plus-one is written as `Name (Host +1)` |
| Player URL | Profile URL. Guests without a Reclub account are left blank. A plus-one uses the host's profile URL |
| Game URL | The meet URL as given, including a private-meet `?at=` token |

## Fees

- A plain amount on the page, such as `€150.00`, is the total. The shared fee is that total divided by the confirmed players, rounded to the cent.
- A **Per Player** amount, such as `€12.00`, is copied into Shared fee. The total is that fee times the confirmed players.

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE).
