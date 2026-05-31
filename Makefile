.PHONY: test check

test:
	python3 -m unittest discover -s tests -v

check:
	python3 -m py_compile imcrawl/cli.py
	python3 -m imcrawl --help >/dev/null
