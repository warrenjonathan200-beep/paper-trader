# Paper Trader

Two stock accounts with **pretend money**, each run by an AI, racing each other and the S&P 500. It uses real prices, but there is no broker and no real orders are ever placed.

- **Careful** has safety rules it cannot break.
- **Wild** has no rules.

Both start with $1,000. A web page on your home network shows their value, holdings, trades and reasons.

> This is an experiment, not investment advice. Pretend trades fill perfectly with no fees, so real results would be worse.

## How it works
- `trader.py` keeps the accounts, fetches prices, checks every decision against the rules, fills the pretend orders and serves the web page. It only uses Python's standard library.
- `ai.py` asks [Claude Code](https://code.claude.com/docs), signed in on the same computer, what each account should own, three times each trading day plus a few early looks. It is only allowed to use web search. This uses up part of your Claude plan's allowance.

The careful account's main rules:

| Rule | Limit |
|---|---|
| In one stock or fund | 30% |
| Outside safe Treasury-bill funds and cash | 40% |
| A stock that falls from its high | sold at 8% |
| The whole account falling from its best | all stocks sold at 5% |

They are near the top of `trader.py` if you want to change them.

## Set it up
Made on a Raspberry Pi 5. It should run on other Linux computers with systemd and Python 3.11 or newer, but that is untested.

1. Install Claude Code and sign in as your normal user.
2. In `paper-trader-ai.service`, change `YOUR-USER` to your login name in all three places.
3. Copy everything into place and start it:

       sudo mkdir -p /opt/paper-trader
       sudo cp trader.py ai.py page.html /opt/paper-trader/
       sudo cp paper-trader.service paper-trader-ai.service /etc/systemd/system/
       sudo systemctl daemon-reload
       sudo systemctl enable --now paper-trader paper-trader-ai

4. Open `http://YOUR-PI:8080` on a device on your home network.

## Good to know
- The web page has no password. It refuses visitors from outside a home network, but don't forward port 8080 on your router.
- Prices come from Yahoo Finance's chart pages, which are not an official service. They can change or stop working, and Yahoo's terms apply.
- The accounts are saved in `/var/lib/paper-trader`.
- To test the rules after installing: `python3 tests/trader-test.py`

The Pi Pet Dashboard project can show these accounts on a small touch screen.

## License
[MIT](LICENSE): free to use, change and share. It comes with no warranty.
