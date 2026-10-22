# Publication roadmap

The repository and v1 formats are frozen. The `v1.0.0rc2` code now includes
separate compression/decompression commands, complete verification, indexed
region extraction, and installed-CLI-only Muxi orchestration. Remaining release
and evidence tasks are:

1. Build the wheel and install it into a clean Muxi environment.
2. Record the release Git commit and wheel SHA256 alongside the frozen model
   revision, model asset-set SHA256, and schema lock.
3. Run a public tiny/mixed FASTA release vector and one 27-Mb Muxi acceptance
   chunk through the installed wheel.
4. Run the installed release candidate on the two T2T-YAO haplotypes with the
   generic 60-rank x 8-GPU launcher.
5. Publish a GitHub Release and archive it with Zenodo or Software Heritage;
   optionally publish the Python distribution to PyPI.

Post-v1 work includes NVIDIA A40/CUDA compatibility validation and per-wave
integrity metadata as either a separate sidecar specification or archive v2.

Storage-profile writers and new `8192/64/b224` experiments are out of scope.
