### <a name="container-notes"></a>Notes for this workflow (container mode)

* **Python 3.12.** biobb_pytorch 5.4.0 asks pip for `torch==2.5.0`, which has no packages for the newest Pythons: create the virtual environment with Python 3.12 (`python3.12 -m venv .venv`), the version the tests use.
