# Publication roadmap

The repository and v1 formats are frozen. The `v1.0.0rc4` candidate includes
separate compression/decompression commands, complete verification, indexed
region extraction, and installed-CLI-only Muxi orchestration. Remaining release
and evidence tasks are:

1. Publish the tagged rc4 wheel as a private GitHub pre-release and install the
   downloaded artifact into a clean Muxi environment.
2. Record the release Git commit and downloaded wheel SHA256 alongside the frozen model
   revision, model asset-set SHA256, and schema lock.
3. Run a public tiny/mixed FASTA release vector and one 27-Mb Muxi acceptance
   chunk through the installed wheel.
4. Run the installed release candidate on complete hg38, then on the two
   complete T2T-YAO haplotypes with the
   generic 60-rank x 8-GPU launcher.
5. Confirm the legal copyright holder and complete citation metadata.
6. Make the repository and final GitHub Release public, archive it with Zenodo
   or Software Heritage, and optionally publish the distribution to PyPI.

Post-v1 work includes NVIDIA A40/CUDA compatibility validation and per-wave
integrity metadata as either a separate sidecar specification or archive v2.

Storage-profile writers and new `8192/64/b224` experiments are out of scope.
