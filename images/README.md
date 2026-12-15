# The Linux image

Every Linux task starts from one shared base image (`images/linux/Dockerfile`)
plus only the packages the task declares in `[metadata].packages`; a task adds
its working directory and nothing else. The shared base is published to GHCR as
a multi-architecture image so contributors pull it instead of rebuilding Ubuntu,
XFCE and Chromium from scratch, and adding a package for one task never
invalidates unrelated tasks.

```bash
python3 -m frontierwork image --base                    # build the shared base image locally
python3 -m frontierwork image --base --name             # print the GHCR base image name
python3 -m frontierwork image --task tasks/<id>         # build the image for one task
python3 -m frontierwork image --task tasks/<id> --name  # print the image name for one task
python3 -m frontierwork image                           # build the all-packages image locally
python3 -m frontierwork image --name                    # print the all-packages image name
python3 -m frontierwork image --dockerfile              # print the combined build file
```

`admit --docker` builds the task's image when it is missing (pulling the
prebuilt `linux-base` image from GHCR automatically, or falling back to a local
build if unavailable). `harbor run` does not: build the task image first with
`python3 -m frontierwork image --task <task-dir>`.

## Layers

A task's environment is five layers. A lower layer is shared by more tasks.

| Layer | What it holds | Where it is defined | Shared by |
|---|---|---|---|
| Platform | The operating system and CPU architecture | `FROM ubuntu:24.04@sha256:...` in `images/linux/Dockerfile` | Every Linux task |
| Interface | What every task needs to be worked on and graded: a shell, Python, git, and the desktop a computer-use agent operates | The rest of `images/linux/Dockerfile` (published by `.github/workflows/publish-linux-base.yml`) | Every Linux task |
| Software | The programs the people used, each at a fixed version | One directory per program under `images/linux/packages/` | Only the tasks that name the package in `[metadata].packages` |
| Task | The working directory as it stood | `environment/workspace/` | One task |
| Run | The agent and its harness, the Harbor environment type, CPU and memory, network policy | `harbor run` options, `task.toml` and `images/agents.toml` | One run |

The first two layers form the prebuilt base image; adding the task's declared
Software packages produces the task's base image. A task's
`environment/Dockerfile` is generated: it names that image and copies the
working directory. The run layer is never in an image.

## The agent

Harbor installs the agent inside the container at the start of every trial. It
downloads the program each time, which takes minutes and fails when the network
does. `images/agents.toml` says where the agents this repository runs are
downloaded, and `run` mounts them from a local cache instead.

```bash
python3 -m frontierwork fetch                                         # download the default version of every agent into cache/
python3 -m frontierwork fetch --version latest                        # download the latest version of every agent
python3 -m frontierwork fetch <agent> --version <version>             # download one version of one agent
python3 -m frontierwork run <agent> -p tasks -m <model> -o <jobs>     # harbor run with the agent mounted
```

Each agent has a default version in `images/agents.toml`: one that ran a task
of this repository to the end. `run` uses it unless the run names another. It
downloads the version's files into `cache/agents/<agent>/<version>/` when they
are not there and mounts each one read-only in `target`; Harbor finds the agent
installed, installs nothing and records the version in the trial's
`result.json`. `run` prints the version it mounted. Versions are kept side by
side, and `cache/` is ignored by git. The image and the task do not change: the
agent stays in the run layer.

The default moves by editing `version`, after the newer release has run a task
to the end. A release can fail on the day it comes out for a reason outside
this repository, such as a model provider that does not accept it yet.

`run` passes every argument after the agent name to `harbor run`.

| Given to `run` | What is mounted |
|---|---|
| Nothing about the version | The default version, downloaded when it is missing. `run` passes `--ak version=<default>` to Harbor. |
| `--ak version=<three numbers>` | That version, downloaded when it is missing |
| `--ak version=latest` | The version the agent's `latest` address names; `run` passes its number to Harbor. When the address or the download is out of reach, the newest version already in the cache. |
| `--mounts` | The mounts given, and the agent's files after them |
| An agent `images/agents.toml` does not name, an environment other than local Docker, or a version that is not cached and cannot be downloaded | Nothing: Harbor installs the agent, at the version above when one is known. A mount reaches a container on this machine only. |
| A task with `interface = "desktop"` (local Docker, agent in `images/agents.toml`) | Also mounts `images/desktop/fw-desktop-mcp` read-only at `/usr/local/bin/fw-desktop-mcp`, passes `--mcp-config images/desktop/mcp.json` (or `images/desktop/mcp-normalized.json` automatically for `gemini*` models or `FW_DESKTOP_COORDS=normalized`), and sets `--ae DISPLAY=:1` unless `--mcp-config` is passed explicitly or `FW_NO_DESKTOP_MCP=1` is set. `computer-1`, `oracle`, and `shell`-only runs are unchanged. |

| Key in `images/agents.toml` | Holds |
|---|---|
| `version` | The default version, three numbers |
| `command`, `target` | The name of the program Harbor starts, and the absolute directory the files are mounted in, which is on `PATH` |
| `latest` | An https address that names the newest version, in its answer or in the address it redirects to; read for `version=latest` only |
| `[<agent>.env]` | Variables set for the agent in every run |
| `[<agent>.platforms."<platform>".<file>]` | One table per file, for linux/amd64 and linux/arm64, named as the file is named in `target`; the command is one of them. `url` is the https download with `{version}` where the version goes; `member` names the file inside the download when it is a tar archive |

Each file is a program that runs on its own. An agent names every file it
starts from its own directory: `codex` starts `codex-code-mode-host` to run
commands and can do no work without it. A release that starts another file
needs that file's table here. `repo-agents-described` checks the form. A
download comes from the publisher's https address, as Harbor's own install
does; `fetch` refuses one that stops early and writes the sha256 of what it
kept beside each file.

## The name

The shared base image is
`ghcr.io/frontierwork/linux-base:<ubuntu release>-<base revision>`, where the
base revision hashes `images/linux/Dockerfile`. Each task's image is
`localhost/frontierwork/linux:<ubuntu release>-<revision>`, where the revision
hashes `images/linux/Dockerfile` plus only the directories under
`images/linux/packages/` listed in the task's `[metadata].packages`. Changing a
package therefore changes the image name only for tasks that declare that
package, and a task built on an older image is refused by `layout-generated`
and `record-current`. The `localhost/` prefix keeps task images local: when a
task image has not been built, Docker fails at once instead of pulling an image
of the same name from a public registry.

## What is pinned

A tag such as `ubuntu:24.04` names a different image every few weeks, and
`apt-get install` takes whatever version the archive holds that day. The shared
base image is pinned by its immutable GHCR tag published by
`.github/workflows/publish-linux-base.yml`, and four rules keep local builds
and package layers reproducible.

| Pin | Written as | What it fixes | Rule |
|---|---|---|---|
| The Ubuntu image | `FROM ubuntu:24.04@sha256:...`, the digest of the multi-architecture index | The starting file system, for linux/amd64 and linux/arm64 alike | `image-from-digest` |
| Optional archive instant | `ARG APT_SNAPSHOT=` (empty by default); set `FW_APT_SNAPSHOT=<YYYYMMDD>T<HHMMSS>Z` to point Ubuntu apt sources at `snapshot.ubuntu.com` | Optional point-in-time archive rebuilds without hard-coupling every local build to snapshot server uptime | `image-apt-snapshot` |
| Each task package | `name=version` after `apt-get install` in `images/linux/packages/`, `name==version` after `pip install` | The build stops when the archive and the listed version disagree | `image-apt-pinned`, `image-pip-pinned` |
| Each downloaded file | `[[download]]` with `url` and `sha256` in a `package.toml` | The build stops when the file's checksum differs | `image-no-fetch`, `package-download` |

When `python3 -m frontierwork image` builds a task image, it first checks for
the matching `linux-base` image locally and then tries `docker pull` from GHCR.
Set `FW_BASE_IMAGE=<image>` to supply a custom base image, or
`FW_NO_BASE_CACHE=1` to force a fresh local build from `images/linux/Dockerfile`.

A local base build on a network that reaches Ubuntu's default archives slowly
can read the packages from a mirror instead: set `FW_APT_MIRROR` to the
mirror's host, for example
`FW_APT_MIRROR=mirrors.tuna.tsinghua.edu.cn python3 -m frontierwork image --base`.
`image-apt-mirror` ensures `ARG APT_MIRROR=` stays empty by default, and the
image name does not change with the mirror.

## Adding a package

A package installs one program at one version.

```
images/linux/packages/<name>-<version>/
├── package.toml    what it is, where it runs, what it provides, what it downloads
├── install.sh      installs the program; runs as root in the package's directory
├── verify.sh       exits 0 only when the installed program runs at that version
└── files/          optional: files install.sh needs
```

| `package.toml` | Holds |
|---|---|
| `description` | One line: the program and its version |
| `platforms` | `linux/amd64`, `linux/arm64` or both. A build for another platform leaves the package out. |
| `provides` | The commands the program puts on `PATH`. The build checks each; no two packages provide the same command. |
| `[[download]]` | `url` (https) and `sha256` of a file to fetch. The build fetches it and places it in `downloads/` beside `install.sh`. |

`install.sh` fetches nothing itself. Inside the image the package is at
`/opt/frontierwork/packages/<name>-<version>/`. `images/linux/packages/mousepad-0.6.1/`
is a package that installs from apt.

1. Write the directory. For an apt package, `apt-cache policy <package>` inside
   the base image prints the version the archive holds.
2. Name the package in `[metadata].packages` of the task that needs it.
3. `python3 -m frontierwork sync <task-dir>` writes the task's image name into
   its `environment/Dockerfile`.
4. `python3 -m frontierwork image --task <task-dir>` builds the task's image on
   top of `linux-base`. The build runs `install.sh`, looks for each command in
   `provides` and runs `verify.sh`; any of them failing stops the build.
5. `python3 -m frontierwork admit --docker <task-dir>` replays the task in its
   image and writes `admission.json`. Unrelated tasks do not declare the new
   package and do not need to be re-admitted.

A package no task names is refused by `repo-packages-used`: add a package in
the change that adds the first task using it, and remove it with the last.

## Why these choices

**Shared prebuilt base, per-task package layer.** Every task shares one common
OS and desktop base (`linux-base`), published as a multi-architecture image on
GHCR so contributors get byte-identical base layers in seconds. Layering only
each task's declared `[metadata].packages` on top keeps package versions pinned
and reusable across tasks while preventing a new task's dependency from forcing
unrelated tasks to rebuild and re-admit.

**Ubuntu 24.04 LTS.** It is the Linux release vendors of professional software
list most often together with 22.04, it is supported until May 2029 where
22.04 ends in May 2027, and it is the image `harbor tasks init` writes into a
new task. Programs that support Red Hat releases only (several EDA and
simulation suites) need an image of their own; none exists yet.

**XFCE on Xvfb.** This is the desktop Harbor's `computer-1` agent uses, on
display `:1`. The image installs it; each task's `entrypoint.sh` starts Xvfb and
waits for it, and `computer-1` starts the XFCE session.

**Chromium from `ppa:xtradeb/apps`.** `computer-1` opens `/usr/bin/chromium`
at start. Ubuntu's own `chromium-browser` and `firefox` packages install a
snap, and a snap does not run in a container; the PPA ships a `.deb` with the
launcher at that path.

**linux/amd64 for reported results.** Many professional programs ship for
x86-64 only. The image also builds for linux/arm64, which is enough to write
and admit a task whose packages exist for both. On an ARM host,
`python3 -m frontierwork image --platform linux/amd64` builds the x86-64 image
under emulation; there the `/usr/bin/chromium` launcher refuses to start,
because it reads the host's CPU flags from `/proc/cpuinfo`, while
`/usr/lib/chromium/chromium` runs.
