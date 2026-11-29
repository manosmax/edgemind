# Test data

Small excerpts (< 1 MB) of the Intel Berkeley Research Lab dataset
(P. Bodik, W. Hong, C. Guestrin, S. Madden, M. Paskin, R. Thibaux, 2004;
https://db.csail.mit.edu/labdata/labdata.html), used only by the unit tests.

- `sample_raw.txt`: the first 400 raw lines plus a few incomplete lines.
- `sample_readings.csv`: prepared (sorted) rows for 2004-03-01 04:30-06:00 UTC,
  a period that contains threshold alarms.

The full dataset is downloaded with `scripts/get_data.sh` into the git-ignored `data/` folder.
