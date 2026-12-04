### <a name="container-notes"></a>Notes for this workflow (container mode)

* **pmx force fields.** **workflow.py** builds the path of the pmx force fields from the running Python (`$CONDA_PREFIX/lib/python<version>/site-packages/pmx/data/mutff/`), so point `CONDA_PREFIX` to the virtual environment after activating it:

    ```shell
    export CONDA_PREFIX=$VIRTUAL_ENV
    ```

    The pmx package (and its force fields) is installed in the virtual environment by **requirements.txt**.

* **Recent compilers (GCC 15 or newer, e.g. Ubuntu 26.04).** `pip` compiles the pmx package from source, and its C code does not build with the C23 standard these compilers use by default (`'bool' cannot be defined via 'typedef'`). Install the requirements telling the compiler to use C17:

    ```shell
    CFLAGS="-std=gnu17" pip install -r requirements.txt
    ```
