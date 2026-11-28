| strategy | safe for % of functions | mean recall | mean tests selected | mean test time | build (s) |
|---|---:|---:|---:|---:|---:|
| run everything | 100.0% | 1.000 | 100.0% | 100.0% | 0 |
| file-level (import graph) | 99.9% | 0.999 | 98.7% | 98.7% | 2.7 |
| function-level, precise | 65.0% | 0.701 | 3.1% | 3.6% | 3.0 |
| + implicit dunders | 75.7% | 0.795 | 14.5% | 14.7% | 3.3 |
| + instance dunders | 71.4% | 0.777 | 7.0% | 7.5% | 2.5 |
| + attribute-by-name | 80.7% | 0.864 | 17.8% | 18.3% | 4.8 |
| + implicit + instance | 76.8% | 0.806 | 15.4% | 15.6% | 3.9 |
| function-level, all fallbacks | 91.6% | 0.949 | 26.9% | 27.1% | 4.6 |
| ideal (dynamic, oracle) | 100.0% | 1.000 | 1.9% | 2.5% | n/a |
