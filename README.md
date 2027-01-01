# Aethero RDFM-Artifact GUI

A Python/Tkinter desktop application that provides a graphical interface for RDFM Artifact CLI.

## Installation/Usage
### The recommended, and simplest, way to use the Aethero RDFM-Artifact GUI is with the AppImage downloaded from [the latest release](https://github.com/Aethero-Company/Aethero-RDFM-Artifact-GUI/releases/latest). However, options are also provided for installation as a Docker container or as a native install.

## Using the AppImage

### Prerequisites

- libfuse

### Quick Start

1. **Download the AppImage**

   Its filename contains the version, such as `RDFM-Artifact-GUI-0.3.0-x86_64.AppImage`. The commands below work with any version, as long as only one is in the directory.

2. **Ensure the AppImage is executable**
   ```bash
   chmod +x RDFM-Artifact-GUI-*-x86_64.AppImage
   ```

3. **Run the application**
   ```bash
   ./RDFM-Artifact-GUI-*-x86_64.AppImage
   ```

4. **Use the CLI**

   If access to the rdfm-artifact CLI is needed, it can be accessed with 
   ```bash
   ./RDFM-Artifact-GUI-*-x86_64.AppImage --cli
   ```
<details>
<summary>Docker Installation</summary>

The launch scripts for the docker container (`rdfm-artifact` and `rdfm-artifact-gui`) map the host user home directory into the home directory of the container user so that file access in the container is 1:1 with the host.

### Prerequisites

- Docker Engine 20.10+ or Docker Desktop
- For GUI mode: X11 display server (Linux) or XQuartz (macOS)

### Quick Start

1. **Clone the repository:**
   ```bash
   git clone https://github.com/Aethero-Company/Aethero-RDFM-Artifact-GUI
   cd Aethero-RDFM-Artifact-GUI
   ```

2. **Installation**
   ```bash
   ./scripts/install.sh docker
   ```
   Note that you may need to restart your shell for the application to be on your PATH.

3. **Run the application**
   ```bash
   rdfm-artifact-gui
   ```

4. **Use the CLI**

   If access to the rdfm-artifact CLI is needed, it can be accessed with 
   ```bash
   rdfm-artifact
   ```
   which exposes the CLI through the docker container.

**Note for X11 forwarding:**
- **Linux**: Should work out of the box
- **Windows**: Run through WSL on a distro that supports WSL GUI applications (e.g. Ubuntu)

### File Permissions

The Docker image is built with your user's UID/GID to ensure files created by `rdfm-artifact` are owned by your host user, not root.
</details>
<details>
<summary>Native Installation</summary>

This method has the following dependencies:

1. CMake >= 3.25.1
2. Go >= 1.26.0

### Automated installer

The automated installation script handles all dependencies for common Linux distributions:

```bash
git clone https://github.com/Aethero-Company/Aethero-RDFM-Artifact-GUI
cd Aethero-RDFM-Artifact-GUI
./scripts/install.sh native
```

**Options**:
```bash
# Skip system dependencies (if already installed)
./scripts/install.sh native --skip-deps

# Skip installing GUI (if only rdfm-artifact CLI is desired)
./scripts/install.sh native --skip-gui
```

After installation, start the application:
```bash
# Artifact GUI
rdfm-artifact-gui
```
Note that you may need to restart your shell for the application to be on your PATH.

</details>

<details>
<summary>Uninstalling</summary>

### Uninstalling Docker Verison

**Remove the run scripts**
```bash
rm ~/.local/bin/rdfm-artifact-gui
rm ~/.local/bin/rdfm-artifact
```
**Remove the docker image**
```bash
docker image rm aethero/rdfm-artifact-gui
```

### Uninstalling Native Version

**rdfm-artifact**:
```bash
rm ~/.local/bin/rdfm-artifact
```
**GUI**:
```bash
pipx uninstall rdfm-artifact-gui
```
</details>

## Container and Multifile Artifacts

These artifacts deliver an archive that is unpacked by another tool on the ECM. The GUI checks the contents against that tool's rules before it creates the artifact.

| Tab | Use it to | Delivered to |
| --- | --- | --- |
| Docker Container | Install or update an app with complete images | `/data/container-updates` |
| Container Delta | Update an app without sending the image layers that the ECM already has | `/data/container-updates` |
| Container Removal | Uninstall an app. Docker volumes are kept | `/data/container-updates` |
| Multifile | Install files and directories anywhere in `/data` | `/data/multifile-updates` |

### Docker Container

Installing or updating an app leaves other apps alone. This needs a container importer that supports `index-append`. For older ones, select **Old container importer (plain index)**. Never send such an artifact to an ECM with the current importer, because it would remove every other managed app.

Images must be built for `linux/arm64`.

### Container Delta

Add each image of the app, then use **Set Base** to choose the release that the ECM has. The base can be:

- An image archive (`docker save`, Docker 25 or newer)
- The `.rdfm` artifact that installed that release, if it contained the full image

The ECM keeps the current release and the one before it, so the base must be one of those. Updating an app replaces its list of images, so include the ones that did not change as well. Use the same release as both the new release and the base for those, which adds only a few KB.

A delta artifact cannot be the base of a later delta. Keep a full archive of each release that you send as a delta.

### Multifile

The destination is always a directory. Files keep their name, and the *contents* of a directory are placed directly in the destination. **Overwrite** deletes everything in the destination first.

This needs an ECM with the transactional `rdfm-multifile`, which has the command `rdfm-multifile-status`. It installs either everything in an update or nothing, so one entry that it rejects stops the whole update. The GUI refuses entries that are certain to be rejected, but it cannot see what is already on the ECM. `rdfm-multifile-status` shows there whether an update was installed, and why not.

- **Reserved directories:** nothing can be installed into these directories, and links must not point into them: `/data/multifile-updates`, `/data/.multifile-staging`, `/data/multifile-update-status`, `/data/.container-staging`, `/data/container-update-status`, `/data/journal` and `/data/kernel-backups`.
- **Links:** symbolic links inside a directory are sent as links, exactly as they are. The output lists those that point to something outside the update, because that has to be on the ECM already. A file or directory that you pick directly is followed if it is a link.
- **Permissions:** files keep their permissions, except that write access for everyone is removed. They belong to root, so a container that runs as another user cannot read a file with permissions such as 0600.

## Development

For development, install with dev dependencies:

```bash
pip install -e '.[dev]'
```

This project uses [ruff](https://github.com/astral-sh/ruff) for code formatting and linting

The tests need Python 3.11.4 or newer. Run them from the root of the repository:

```bash
python3 -m unittest discover -s tests -t .
```
