# Docker

The image is built in two stages: the web UI is built with Node.js, the runtime image contains only the Python backend (dependencies installed from the hash-pinned `backend/requirements.lock`) and the static UI. Base images are pinned by digest. The container runs as an unprivileged user with a read-only root filesystem, no capabilities and `no-new-privileges`; `privileged: true` is not needed.

## Host preparation

The same as for native operation (see the main README):

- udev rule granting access to the Commander PRO (`1b1c:0c10`) **only**, e.g. group `plugdev`, mode `0660`. Other hidraw devices stay root-only, so the container cannot open them.
- `corsair_cpro` must not be bound to the controller (`blacklist corsair_cpro`).

## Configuration

```sh
cp .env.example .env
getent group plugdev          # → COMCONTROL_GID (group of the controller's hidraw node)
```

Set `COMCONTROL_GID` in `.env`. For LAN access set `COMCONTROL_BIND=0.0.0.0` and `COMCONTROL_ALLOWED_HOSTS` to the host names used in the browser.

The controller itself is not configured here: assign it once in the web UI under “Settings”. It is then recognised by its USB serial number on every start, regardless of the USB port.

## Running

`compose.yaml` uses the published image `ghcr.io/memc0re/comcontrol:latest`. Use `deploy/comcontrol-compose` instead of `docker compose`, in the directory that contains `compose.yaml` and `.env`. It accepts the same arguments and adds the hidraw major number of the running kernel:

```sh
deploy/comcontrol-compose pull
deploy/comcontrol-compose up -d
deploy/comcontrol-compose logs -f
```

### Starting at boot

The container does not come back by itself after a reboot or a crash; a systemd service takes care of that. `compose.yaml`, `.env` and the `deploy` directory must be in the same directory, `/opt/comcontrol` in the example. Run there:

```sh
sed "s|/opt/comcontrol|$PWD|g" deploy/comcontrol.service | sudo tee /etc/systemd/system/comcontrol.service
sudo systemctl daemon-reload
sudo systemctl enable --now comcontrol
systemctl status comcontrol
```

The service runs the script as root, so only trusted users should be able to write to that directory.

Why not `restart: unless-stopped`: the kernel assigns the hidraw major number dynamically, and it can change on every boot. The device rule of a container is fixed when the container is created. Docker would start the old container with the outdated rule, and the backend would report `permission_denied`. The service recreates the container whenever the number has changed; the data volume is kept.

With the service enabled, stop ComControl with `sudo systemctl stop comcontrol`; after `deploy/comcontrol-compose down` the service would start it again.

### Updating from a version with `HIDRAW_MAJOR` in `.env`

1. Stay in the same directory (Compose derives the name of the data volume from the directory name) and replace `compose.yaml`; add the `deploy` directory.
2. Remove `HIDRAW_MAJOR` and `COMCONTROL_USB_PATH` from `.env`.
3. Run `deploy/comcontrol-compose pull` and set up the service as described above. `enable --now` recreates the container.

Leave the controller at its current USB port until the new version has connected once: the existing assignment by USB port is then replaced by the serial number of the controller found there. If the port has already changed, assign the controller again in the web UI.

### Published image

The workflow `.github/workflows/docker-publish.yml` in the GitHub repository [memc0re/ComControl](https://github.com/memc0re/ComControl) builds the image from the `Dockerfile` and pushes it to the GitHub Container Registry when a release is published. Release tags must be semantic versions (e.g. `v0.2.0`); the image then gets the tags `0.2.0`, `0.2` and `latest` (pre-releases do not move `latest`).

Before an image is pushed, the workflow
- takes the version from the release tag and writes it into `backend/pyproject.toml` and `frontend/package.json` (`scripts/set_version.py`; the repository itself only carries the placeholder `0.0.0`, nothing is committed back). Accepted tags are `vX.Y.Z` and pre-releases `vX.Y.Z-alpha.N`, `-beta.N`, `-rc.N`; any other tag fails the workflow. The dashboard shows this version; local builds show `0.0.0`,
- runs the backend tests and the frontend checks,
- builds each platform natively (amd64, arm64) with provenance attestation and SBOM, and starts the image in simulator mode as a smoke test (health endpoint and web UI).

The version tags and `latest` are only set after all of this has passed.

- Until the first release is published, no image exists; build locally (see below).
- If the package is private on GitHub, log in first: `docker login ghcr.io` with a personal access token that has `read:packages`.
- To pin a version instead of following `latest`, change the `image:` line in `compose.yaml`, e.g. to `ghcr.io/memc0re/comcontrol:0.2`.

### Building locally

`compose.build.yaml` replaces the published image with a build from the current checkout:

```sh
deploy/comcontrol-compose -f compose.yaml -f compose.build.yaml up -d --build
```

To let the systemd service use the local image as well, add `COMPOSE_FILE=compose.yaml:compose.build.yaml` to `.env`. The service never builds; build once with `deploy/comcontrol-compose build` first, and again after changes.

Open `http://<host>:8080`, log in with `admin` / `admin` on the first start and change the password.

## How device access works

- The hidraw node number (`/dev/hidrawN`) can change on every reconnect, so passing a single device node is not enough. The host's `/dev` is mounted read-only at `/hostdev` (`COMCONTROL_DEV_DIR`), and a device cgroup rule allows hidraw character devices. A reconnected controller with a new number is therefore visible without restarting the container.
- The rule needs the hidraw major number, which `deploy/comcontrol-compose` reads from `/proc/devices` on every call. A rule for all character devices would avoid this, but would also open every world-accessible device of the host to the container.
- The controller is identified by its USB serial number from sysfs; the backend opens nothing else. The device node is locked with `flock`, so a `commander-probe` on the host cannot talk to the controller at the same time.

## Host temperature

The dashboard shows the CPU or system temperature of the host if there is a sensor, and nothing otherwise. The container reads it from `/sys`, which Docker mounts read-only by default; no extra mount, device or privilege is needed.

- In an LXC container (e.g. on Proxmox VE) the kernel is shared, so it is the temperature of the physical host.
- A virtual machine usually has no such sensor; nothing is shown.

To check what is available: `grep . /sys/class/hwmon/hwmon*/name /sys/class/thermal/thermal_zone*/type`.

## Data

All persistent data (database with configuration, history, alarms, fail-safe state and the administrator account) lives in the volume `comcontrol-data` mounted at `/data`. Keep the volume when updating:

```sh
deploy/comcontrol-compose pull
sudo systemctl restart comcontrol      # without the service: deploy/comcontrol-compose up -d
```

`down -v` deletes the volume and with it all data.

## Health

The image has a health check on `/api/v1/health`. It reports a reachable backend; whether the hardware works is in the response body (`"hardware": "ok" | "unavailable"`) and in the UI.

## Verification status

On the development setup (one PWM fan, one sensor) the locally built container passed the hardware acceptance test (`COMCONTROL_HW_BASE_URL=http://127.0.0.1:8080 npm run test:hardware` against a fresh volume with the controller assigned): live values in the UI, 5-second updates, fixed power and curve changes. Data persisted across container re-creation (changed password kept, stored settings re-applied on start). With an outdated major number the container reported `permission_denied`; `deploy/comcontrol-compose` recreated it and access was granted again (simulated by a wrong number, not by a reboot). Moving the controller to another USB port while the container was running was verified with the real controller: the loss was reported within one poll, and the controller was found at the new port without a restart or reassignment. The host temperature was verified in a container on an AMD PC (`k10temp`) and on a Raspberry Pi 3+, but **not** in an LXC container. **Not verified** in the container: the systemd service across a real reboot, the fail-safe reaction after a reconnect, resume from standby.
