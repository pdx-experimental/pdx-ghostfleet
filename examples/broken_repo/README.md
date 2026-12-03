# broken_repo (synthetic demo)

A tiny invoice library with one deliberate bug in `apply_discount`. Three of the six tests fail.
Run the tests with the standard library only:

```
python -m unittest discover -s tests -t .
```
