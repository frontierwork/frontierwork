# The Linux image

Every Linux task runs in one image. It holds what all tasks share and the
programs any task uses; a task adds its working directory and nothing else.
The image is not planned ahead: a program enters it when a task needs it.

```bash
python3 -m frontierwork image                 # build it for this machine
python3 -m frontierwork image --name          # print its name
python3 -m frontierwork image --dockerfile    # print the build file it is built from
```

`admit --docker` builds the image when it is missing. `harbor run` does not:
build it first.

## Layers

A task's environment is five layers. A lower layer is shared by more tasks.

| Layer | What it holds | Where it is defined | Shared by |
|---|---|---|---|
| Platform | The operating system and CPU architecture | `FROM ubuntu:24.04@sha256:...` in `images/linux/Dockerfile` | Every Linux task |
| Interface | What every task needs to be worked on and graded: a shell, Python, git, and the desktop a computer-use agent operates | The rest of `images/linux/Dockerfile` | Every Linux task |
| Software | The programs the people used, each at a fixed version | One directory per program under `images/linux/packages/` | Every Linux task; a task names the ones it uses in `[metadata].packages` |
| Task | The working directory as it stood, and the files each event releases | `environment/workspace/` and `steps/<stage>/workdir/` | One task |
| Run | The agent and its harness, the Harbor environment type, CPU and memory, network policy, the verifier's clean container | `harbor run` options and `task.toml` | One run |

The first three layers are the image. A task's `environment/Dockerfile` is
generated: it names the image and copies the working directory. The run layer
is never in an image.

## The name

The image is `localhost/frontierwork/linux:<ubuntu release>-<revision>`. The
revision is a hash of the build file and of every file under `images/linux/`,
so the name changes whenever the content does, and a task built on an older
image is refused by `layout-generated` and `record-current`. The `localhost/`
prefix keeps the name local: when the image has not been built, Docker fails at
once instead of pulling an image of the same name from a public registry.

Two builds of one revision install the same packages and still differ in file
timestamps, so their digests differ. Naming the image by digest takes one built
copy in a registry.

## What is pinned

A tag such as `ubuntu:24.04` names a different image every few weeks, and
`apt-get install` takes whatever version the archive holds that day. Four pins
make a later build install the same programs.

| Pin | Written as | What it fixes | Rule |
|---|---|---|---|
| The Ubuntu image | `FROM ubuntu:24.04@sha256:...`, the digest of the multi-architecture index | The starting file system, for linux/amd64 and linux/arm64 alike | `image-from-digest` |
| The archive instant | `ENV APT_SNAPSHOT=<YYYYMMDD>T<HHMMSS>Z`; the apt sources point at `snapshot.ubuntu.com/ubuntu/<instant>/` and, for Chromium, `snapshot.ppa.launchpadcontent.net/xtradeb/apps/ubuntu/<instant>/` | The version of every package apt installs, dependencies included, in the Dockerfile and in every package | `image-apt-snapshot` |
| Each named package | `name=version` after `apt-get install`, `name==version` after `pip install` | The build stops when the archive and the listed version disagree | `image-apt-pinned`, `image-pip-pinned` |
| Each downloaded file | `[[download]]` with `url` and `sha256` in a `package.toml` | The build stops when the file's checksum differs | `image-no-fetch`, `package-download` |

The snapshot server speaks HTTPS only and the Ubuntu image holds no CA
certificates. The first two apt calls therefore skip the TLS check to fetch
`ca-certificates`; apt still verifies the archive signature on every index and
package, and every later call checks TLS.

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
   the image prints the version the snapshot holds.
2. `python3 -m frontierwork image` builds the image. The build runs
   `install.sh`, looks for each command in `provides` and runs `verify.sh`; any
   of them failing stops the build.
3. `python3 -m frontierwork sync` writes the new image name into every task.
4. `python3 -m frontierwork admit --docker tasks examples` replays every task
   in the new image and rewrites each `admission.json`. A package that disturbs
   another task's programs shows up here as a failed replay.
5. Name the package in `[metadata].packages` of the task that needs it.

A package no task names is refused by `repo-packages-used`: add a package in
the change that adds the first task using it, and remove it with the last.

To move to newer packages, set `APT_SNAPSHOT` to a later instant, build, and
replace each version apt reports as not found with the one the new snapshot
holds. Then follow steps 3 and 4.

## Why these choices

**One image for all tasks.** The agent meets the same machine in every task,
a task's environment is a list of package names and a directory, and one build
serves every run. The cost is that a new package changes the image under every
task; step 4 above pays it by replaying all of them.

**Ubuntu 24.04 LTS.** It is the Linux release vendors of professional software
list most often together with 22.04, it is supported until May 2029 where
22.04 ends in May 2027, and it is the image `harbor tasks init` writes into a
new task. Programs that support Red Hat releases only (several EDA and
simulation suites) need an image of their own; none exists yet.

**XFCE on Xvfb.** This is the desktop Harbor's `computer-1` agent starts, on
display `:1`. The image installs it and does not start it: the agent's harness
does, so the verifier's container has no desktop running.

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
