# Phase 5 slice 5.5: table retrieval, needed-table recall on Spider

Tables kept by src/nl2sql/data/table_retrieval.py (question words in table and column names, value matches, plus bridge tables joining two kept ones) against the tables each gold query reads, beside a baseline that keeps the first k tables. Only baseball_1 is above the 20 tables at which retrieval would run; databases with 15 to 20 tables are outside the deployed rule and are included only to have more questions, where large k keeps most of the schema. No model run: the model never saw partial schemas in training (PLAN §6), so retrieval is not judged by the keep rule; k is to be tuned on the test set (PLAN §4.1).

Code commit 3051226; Spider question files sha256 train_spider.json c43d0d72e59e, train_others.json 7adb04af470b, dev.json 30d64a3fccde.

| databases | questions | rule | k | tables kept (mean) | needed tables kept | questions with all needed tables kept |
|---|---|---|---|---|---|---|
| all 7 databases with 15+ tables | 720 | retrieval | 4 | 3.7 | 79.6% | 65.8% |
| all 7 databases with 15+ tables | 720 | retrieval | 6 | 4.9 | 83.5% | 68.6% |
| all 7 databases with 15+ tables | 720 | retrieval | 8 | 5.8 | 84.1% | 68.9% |
| all 7 databases with 15+ tables | 720 | retrieval | 10 | 6.4 | 85.4% | 71.1% |
| all 7 databases with 15+ tables | 720 | retrieval | 12 | 6.8 | 87.3% | 76.5% |
| all 7 databases with 15+ tables | 720 | first k tables (baseline) | 4 | 4.0 | 28.9% | 11.7% |
| all 7 databases with 15+ tables | 720 | first k tables (baseline) | 6 | 6.0 | 38.0% | 18.9% |
| all 7 databases with 15+ tables | 720 | first k tables (baseline) | 8 | 8.0 | 51.8% | 29.0% |
| all 7 databases with 15+ tables | 720 | first k tables (baseline) | 10 | 10.0 | 64.8% | 40.6% |
| all 7 databases with 15+ tables | 720 | first k tables (baseline) | 12 | 12.0 | 74.5% | 57.1% |
| baseball_1 (26 tables, the only one above 20) | 82 | retrieval | 4 | 4.7 | 94.5% | 91.5% |
| baseball_1 (26 tables, the only one above 20) | 82 | retrieval | 6 | 6.7 | 98.2% | 96.3% |
| baseball_1 (26 tables, the only one above 20) | 82 | retrieval | 8 | 8.2 | 98.2% | 96.3% |
| baseball_1 (26 tables, the only one above 20) | 82 | retrieval | 10 | 9.8 | 98.2% | 96.3% |
| baseball_1 (26 tables, the only one above 20) | 82 | retrieval | 12 | 11.2 | 98.2% | 96.3% |
| baseball_1 (26 tables, the only one above 20) | 82 | first k tables (baseline) | 4 | 4.0 | 6.1% | 0.0% |
| baseball_1 (26 tables, the only one above 20) | 82 | first k tables (baseline) | 6 | 6.0 | 6.1% | 0.0% |
| baseball_1 (26 tables, the only one above 20) | 82 | first k tables (baseline) | 8 | 8.0 | 6.1% | 0.0% |
| baseball_1 (26 tables, the only one above 20) | 82 | first k tables (baseline) | 10 | 10.0 | 8.1% | 0.0% |
| baseball_1 (26 tables, the only one above 20) | 82 | first k tables (baseline) | 12 | 12.0 | 8.1% | 0.0% |

| database | tables | questions scored | gold not parsed | gold reads no schema table |
|---|---|---|---|---|
| academic | 15 | 181 | 0 | 0 |
| baseball_1 | 26 | 82 | 0 | 0 |
| cre_Drama_Workshop_Groups | 18 | 82 | 0 | 0 |
| cre_Theme_park | 16 | 84 | 0 | 0 |
| hospital_1 | 15 | 100 | 0 | 0 |
| imdb | 16 | 109 | 0 | 0 |
| sakila_1 | 16 | 82 | 0 | 0 |
