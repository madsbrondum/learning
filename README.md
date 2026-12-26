# learning

Playground for courses and experiments. History here is loose on purpose: commit often, straight to `main`.

```
fastai/    fast.ai course experiments and homework (the book itself lives in the fastbook fork)
solveit/   solve-it dialogs and exercises
scratch/   throwaway tests
gb_prices/ GB power prices and a day-ahead baseline (start with baseline.ipynb)
weather/   GB wind, solar and temperature fetcher (Open-Meteo)
```

Once per clone, strip notebook outputs on commit:

```bash
uvx nbstripout --install
```

`gb_prices/` and `weather/` need: `pip install pandas requests scikit-learn matplotlib jupyter`
