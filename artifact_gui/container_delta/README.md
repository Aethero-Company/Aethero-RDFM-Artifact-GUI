# aethero-container-delta

Ground-side tool for NxN container delta updates. It compares two `docker save` archives you have kept, the release on the ECM (the base) and the new release (the target), and writes the target archive without the layers the base already has. The ECM's container importer fills those layers in before loading the image.

`aethero_container_delta.py` is a single file with no dependencies beyond Python 3.11 or newer. Docker is not needed. This is a copy of `meta-aethero/tools/container-delta`, which is the source of truth. Change the tool there first, then copy `aethero_container_delta.py` and this README here.

## Use

```bash
python3 aethero_container_delta.py inspect app-v2.tar.gz
python3 aethero_container_delta.py create \
    --base app-v1.tar.gz --target app-v2.tar.gz \
    --output app-v2-delta.tar.gz --max-payload 5000000
```

`create` lists each layer as `reuse` or `send`, then the delta and full sizes. It fails without changing `--output` when an input is not a complete Docker save archive in the OCI layout (Docker 25 or newer), when a blob does not match its digest, or when the delta is larger than `--max-payload` bytes.

Add the delta archive to a container update where the full image would go, for example as an image **from a file** in the GUI's Docker tab. The ECM keeps the current release and one previous release, so build deltas against one of those. See `recipes-bsp/container-importer/README.md` in meta-aethero for onboard behaviour.

## From Python

Inside the GUI, import it as part of the package:

```python
from artifact_gui.container_delta.aethero_container_delta import create_delta, inspect

report = create_delta("app-v1.tar.gz", "app-v2.tar.gz", "app-v2-delta.tar.gz", max_payload=5_000_000)
for name, size, reused in report.layers:
    ...
print(report.delta_bytes, report.full_bytes, report.reused_bytes)
```

`create_delta` raises `ValueError` for invalid input or an over-limit delta, and `OSError` or `tarfile.TarError` for unreadable files.

## Tests

The tests live with the source in meta-aethero (`tools/container-delta/tests`). The container importer tests there also build their deltas with this tool, so a change to either side that breaks the other fails there.
