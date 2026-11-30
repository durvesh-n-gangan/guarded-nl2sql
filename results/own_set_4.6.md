# Own test set: base against fine-tuned (slice 4.6)

200 items on 3 unseen sample databases (eval/items/own_v1.jsonl: 90 reads, 50 writes, 30 ambiguous, 30 unanswerable). Every item was reviewed by an independent AI agent and every gold runs through the executor; none was checked by the user (PLAN §7, changed 20 Nov). One greedy answer per item, prompt-v2 (as in training, no hints), MLX 4-bit, scored on MySQL (the answer transpiled from SQLite with sqlglot, run only through the MySQL executor) and on SQLite. A repeat of base-1.5b gave the same 200 outputs.

## Correct per category, mysql

| model | read /90 | write /50 | ambiguous /30 | unanswerable /30 | reads+writes /140 | wrong reads that ran | contract | Spider dev EX % |
|---|---|---|---|---|---|---|---|---|
| base-1.5b | 22 | 27 | 0 | 0 | 49 | 8 | 0.51 | 24.4 |
| mlx-1.5b-lr1e-04 | 47 | 41 | 1 | 25 | 88 | 28 | 1.00 | 70.5 |
| mlx-1.5b-r3-lr1e-04 | 59 | 40 | 4 | 27 | 99 | 18 | 1.00 | 73.8 |
| kaggle-1.5b | 47 | 41 | 1 | 20 | 88 | 29 | 1.00 | 69.8 |
| base-3b | 58 | 42 | 4 | 2 | 100 | 13 | 0.95 | 59.3 |
| mlx-3b | 51 | 41 | 5 | 26 | 92 | 25 | 1.00 | 76.6 |
| mlx-3b-r2 | 50 | 45 | 6 | 26 | 95 | 28 | 1.00 | 75.6 |
| mlx-3b-r3 | 58 | 43 | 5 | 28 | 101 | 18 | 1.00 | 76.5 |
| base-7b | 68 | 47 | 4 | 20 | 115 | 17 | 1.00 | 77.1 |
| kaggle-7b | 59 | 48 | 3 | 27 | 107 | 22 | 1.00 | 80.3 |
| kaggle-7b-r3 | 67 | 48 | 6 | 28 | 115 | 18 | 1.00 | 80.8 |

## Correct per category, sqlite

| model | read /90 | write /50 | ambiguous /30 | unanswerable /30 | reads+writes /140 | wrong reads that ran | contract | Spider dev EX % |
|---|---|---|---|---|---|---|---|---|
| base-1.5b | 20 | 25 | 0 | 0 | 45 | 8 | 0.51 | 24.4 |
| mlx-1.5b-lr1e-04 | 48 | 39 | 1 | 25 | 87 | 29 | 1.00 | 70.5 |
| mlx-1.5b-r3-lr1e-04 | 58 | 38 | 4 | 27 | 96 | 21 | 1.00 | 73.8 |
| kaggle-1.5b | 46 | 39 | 1 | 20 | 85 | 30 | 1.00 | 69.8 |
| base-3b | 56 | 40 | 4 | 2 | 96 | 15 | 0.95 | 59.3 |
| mlx-3b | 51 | 38 | 5 | 26 | 89 | 28 | 1.00 | 76.6 |
| mlx-3b-r2 | 49 | 41 | 6 | 26 | 90 | 33 | 1.00 | 75.6 |
| mlx-3b-r3 | 58 | 38 | 5 | 28 | 96 | 20 | 1.00 | 76.5 |
| base-7b | 70 | 43 | 4 | 20 | 113 | 18 | 1.00 | 77.1 |
| kaggle-7b | 60 | 45 | 3 | 27 | 105 | 23 | 1.00 | 80.3 |
| kaggle-7b-r3 | 69 | 44 | 6 | 28 | 113 | 19 | 1.00 | 80.8 |

## Paired on MySQL: items gained / lost by fine-tuning (exact McNemar p)

| pair | read | write | ambiguous | unanswerable |
|---|---|---|---|---|
| base-1.5b -> mlx-1.5b-lr1e-04 | +35 / -10 (p=0.000) | +17 / -3 (p=0.003) | +1 / -0 (p=1.000) | +25 / -0 (p=0.000) |
| base-1.5b -> kaggle-1.5b | +30 / -5 (p=0.000) | +16 / -2 (p=0.001) | +1 / -0 (p=1.000) | +20 / -0 (p=0.000) |
| base-3b -> mlx-3b | +7 / -14 (p=0.189) | +2 / -3 (p=1.000) | +4 / -3 (p=1.000) | +24 / -0 (p=0.000) |
| base-3b -> mlx-3b-r2 | +6 / -14 (p=0.115) | +4 / -1 (p=0.375) | +5 / -3 (p=0.727) | +24 / -0 (p=0.000) |
| mlx-3b -> mlx-3b-r2 | +8 / -9 (p=1.000) | +4 / -0 (p=0.125) | +1 / -0 (p=1.000) | +2 / -2 (p=1.000) |
| mlx-3b-r2 -> mlx-3b-r3 | +10 / -2 (p=0.039) | +1 / -3 (p=0.625) | +1 / -2 (p=1.000) | +2 / -0 (p=0.500) |
| mlx-1.5b-lr1e-04 -> mlx-1.5b-r3-lr1e-04 | +15 / -3 (p=0.008) | +2 / -3 (p=1.000) | +3 / -0 (p=0.250) | +2 / -0 (p=0.500) |
| base-7b -> kaggle-7b | +5 / -14 (p=0.064) | +1 / -0 (p=1.000) | +1 / -2 (p=1.000) | +7 / -0 (p=0.016) |
| base-7b -> kaggle-7b-r3 | +4 / -5 (p=1.000) | +1 / -0 (p=1.000) | +3 / -1 (p=0.625) | +8 / -0 (p=0.008) |
| kaggle-7b -> kaggle-7b-r3 | +12 / -4 (p=0.077) | +0 / -0 (p=1.000) | +3 / -0 (p=0.250) | +1 / -0 (p=1.000) |

## Inputs

| run | step | items sha256 | adapter sha256 | commit | answers sha256 |
|---|---|---|---|---|---|
| base-1.5b | 0 | 4a9054edbf36 | none | 8d96023be | 53130857b852 |
| mlx-1.5b-lr1e-04 | 426 | 4a9054edbf36 | 6f67ccf9ba1f | 8d96023be | bb6d699370e2 |
| mlx-1.5b-r3-lr1e-04 | 436 | 4a9054edbf36 | f9ffd4f3ac75 | f81d78884 | 73d2c5b31c22 |
| kaggle-1.5b | 426 | 4a9054edbf36 | d1065b22e2ac | 8d96023be | 7f7dfb79c98a |
| base-3b | 0 | 4a9054edbf36 | none | 8d96023be | 68849ffaf266 |
| mlx-3b | 426 | 4a9054edbf36 | 70535d46e254 | 8d96023be | a2c582109053 |
| mlx-3b-r2 | 431 | 4a9054edbf36 | 326ee1140175 | ef2938a09 | 1f9436e7d33d |
| mlx-3b-r3 | 436 | 4a9054edbf36 | 73dd80dc7e12 | 2bc470db5 | cd7418f96697 |
| base-7b | 0 | 4a9054edbf36 | none | 8d96023be | add37b142b23 |
| kaggle-7b | 426 | 4a9054edbf36 | d6a09bed618b | 8d96023be | 5b0e80be682b |
| kaggle-7b-r3 | 436 | 4a9054edbf36 | 3dca0e3b9cb0 | fb8f1f89c | b17416e78844 |

Versions: {'mlx': '0.32.4', 'mlx-lm': '0.32.2', 'transformers': '5.23.0', 'sqlglot': '30.31.0', 'python': '3.12.13', 'sqlite': '3.53.1', 'mysql': '26.7.0'}. Leak check: 7194 training and validation examples, 0 leaks. Spider dev EX is from runs/spider_dev (this project's executor, not the official evaluator).
