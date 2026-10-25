# Runtime environments

Install accelerator-specific PyTorch separately before installing GenosArc.
The CUDA environment file intentionally does not pin a universal PyTorch wheel
because the correct wheel depends on the host driver and CUDA runtime. MetaX
C550 requires the vendor-provided PyTorch build.

Official v1 and publication-validation environment:

- MetaX C550: Python 3.10.10, PyTorch
  `2.6.0+metax20251108.683`, Transformers 4.52.4, and NumPy 1.26.4.

`muxi-c550-v1-runtime-lock.json` records the machine-readable environment
fingerprint observed during the successful rc3 27-Mb acceptance run. The rc4
acceptance must capture a fresh `pip freeze` and runtime report; the historical
snapshot is evidence, not a portable installer, because the accelerator stack
is supplied by the Muxi platform and includes vendor wheel locations.

`muxi-c550-rc4-requirements.txt` is the exact rc4 user-space Python lock. It is
installed inside a task-local virtual environment created with
`--system-site-packages`; it intentionally excludes PyTorch and every MetaX
runtime package. `release/build-requirements.txt` separately pins the tools
that create release artifacts.

`environment-cuda.yml` is only a portable development environment. It is not
the publication runtime lock and does not imply CUDA archive compatibility.

Planned post-v1 compatibility environment, not yet an official support claim:

- NVIDIA A40: Python 3.10.18, PyTorch 2.7.1+cu126.

An archive is expected to be decoded on the platform/runtime family used to
create it unless a platform pair has been explicitly validated. Cross-platform
archive interchange is not currently claimed.
