# Runtime environments

Install accelerator-specific PyTorch separately before installing GenosArc.
The CUDA environment file intentionally does not pin a universal PyTorch wheel
because the correct wheel depends on the host driver and CUDA runtime. MetaX
C550 requires the vendor-provided PyTorch build.

Official v1 and publication-validation environment:

- MetaX C550: Python 3.10.10, PyTorch 2.6.0 MetaX build.

Planned post-v1 compatibility environment, not yet an official support claim:

- NVIDIA A40: Python 3.10.18, PyTorch 2.7.1+cu126.

An archive is expected to be decoded on the platform/runtime family used to
create it unless a platform pair has been explicitly validated. Cross-platform
archive interchange is not currently claimed.
