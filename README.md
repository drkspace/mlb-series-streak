# MLB Series Streak

Get the length of every series streak in MLB history

## Usage

1. Clone the repo

```bash
git clone https://github.com/drkspace/mlb-series-streak.git
```

2. Setup a [boxball](https://github.com/droher/boxball) Postgres columnar instance.
I think You can use the regular postgres version if you want.

3. You need to set the following environment variables for your boxball instance

```bash
POSTGRES_HOST=localhost
POSTGRES_PORT=5432
POSTGRES_PASSWORD=postgres
POSTGRES_USER=postgres
```

You can also create a `.env` file with these values

4. I recommend running this via [uv](https://docs.astral.sh/uv/)

```bash
uv run --env-file .env main.py > out.csv
```

You can omit `--env-file .env` if you are using straight environment variables.