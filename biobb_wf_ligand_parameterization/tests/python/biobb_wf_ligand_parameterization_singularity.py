"""Step-by-step pytest for the SINGULARITY flavour of biobb_wf_ligand_parameterization.

This reuses the exact same step functions as ``biobb_wf_ligand_parameterization.py``
(the standard conda flavour); the only difference is the config passed via
``--config`` (``../../python/workflow.singularity.yml``). In that config every step
carries a ``container_image`` (a depot.galaxyproject.org singularity URL) +
``container_path: singularity``, so biobb runs the executables (babel, acpype) inside
a singularity container while the python biobb code runs natively (pip-installed).

Note: the two steps here both map to the same biobb_chemistry image, which biobb
(biobb_common >= 5.4.0) pulls once into ``$BIOBB_SINGULARITY_DIR`` (default
``~/.biobb/singularity``) and reuses for the second step.

Run it with the dedicated script (pip-installs the biobb packages from
``python/requirements.txt``):

    biobb_wf_ligand_parameterization/tests/python/run_container_test.sh singularity

or, if the environment + singularity are already ready, directly:

    pytest biobb_wf_ligand_parameterization_singularity.py \
        --config ../../python/workflow.singularity.yml --remove
"""
from biobb_wf_ligand_parameterization import (  # noqa: F401
    test_step2_babel_minimize,
    test_step3_acpype_params_gmx,
)
