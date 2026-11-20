# Base images

Every task image starts from a FrontierWork base. A base holds what all tasks
on one platform share; a task adds only its own programs and its working
directory.

```bash
python3 -m frontierwork base                 # build both bases for this machine
python3 -m frontierwork base linux-desktop   # build one
python3 -m frontierwork base --list          # print the image names
```

`admit --docker` builds a base that is missing. `harbor run` does not: build
the bases first.

## Layers

A task's environment is five layers. A lower layer is shared by more tasks.

| Layer | What it holds | Where it is defined | Shared by |
|---|---|---|---|
| Platform | The operating system and CPU architecture | `FROM ubuntu:24.04@sha256:...` in `bases/linux/Dockerfile` | Every Linux task |
| Interface | What every task needs to be worked on and graded: `shell`, or `shell` plus a desktop | The `shell` and `desktop` targets in `bases/linux/Dockerfile` | Every task with that interface |
| Software | The programs the person used, each at a fixed version | `RUN` lines after `FROM` in the task's `environment/Dockerfile` | Tasks that use the same programs |
| Task | The working directory as it stood, and the files each event releases | `environment/workspace/` and `steps/<stage>/workdir/` | One task |
| Run | The agent and its harness, the Harbor environment type, CPU and memory, network policy, the verifier's clean container | `harbor run` options and `task.toml` | One run |

The first two layers are the base image. The software and task layers are the
task image. The run layer is never in an image.

Tasks that install the same program with identical `RUN` lines directly after
`FROM` share that Docker layer on a machine that builds both.

## The two bases

| Image | Holds | Size (arm64) |
|---|---|---|
| `localhost/frontierwork/linux-shell:24.04-r2` | Ubuntu 24.04 LTS, Python 3.12, `python3-venv`, git, curl, CA certificates; `LANG=C.UTF-8`, time zone UTC | 220 MB |
| `localhost/frontierwork/linux-desktop:24.04-r2` | `linux-shell` plus Xvfb, XFCE 4.18, `xfce4-terminal`, `xdotool`, `wmctrl`, ImageMagick, `cwebp`, DejaVu, Liberation and Noto CJK fonts, Chromium | 1.19 GB |

The `localhost/` prefix keeps the name local: when a base has not been built,
Docker fails at once instead of pulling an image of the same name from a
public registry.

## What is pinned

A tag such as `ubuntu:24.04` names a different image every few weeks, and
`apt-get install` takes whatever version the archive holds that day. Three
pins in `bases/linux/Dockerfile` make a later build install the same programs.

| Pin | Written as | What it fixes |
|---|---|---|
| The Ubuntu image | `FROM ubuntu:24.04@sha256:...`, the digest of the multi-architecture index | The starting file system, for linux/amd64 and linux/arm64 alike |
| The archive instant | `ENV APT_SNAPSHOT=<YYYYMMDD>T<HHMMSS>Z`; the apt sources point at `snapshot.ubuntu.com/ubuntu/<instant>/` and, for Chromium, `snapshot.ppa.launchpadcontent.net/xtradeb/apps/ubuntu/<instant>/` | The version of every package apt installs, dependencies included, in the base and in every task image built on it |
| Each named package | `name=version` on the `apt-get install` line | The build stops when the archive instant and the listed version disagree |

Versions at snapshot `20261120T000000Z`:

| Target | Packages |
|---|---|
| `shell` | `ca-certificates` 20260816ubuntu0.24.04.2, `curl` 8.5.0-2ubuntu10.16, `git` 1:2.43.0-1ubuntu7.4, `python3` and `python3-venv` 3.12.3-0ubuntu2.1, `tzdata` 2026e-0ubuntu0.24.04.1 |
| `desktop` | `xvfb` 2:21.1.12-1ubuntu1.9, `xfce4` 4.18, `xfce4-terminal` 1.1.3-1build1, `dbus-x11` 1.14.10-4ubuntu4.1, `xdotool` 1:3.20160805.1-5build1, `wmctrl` 1.07-7ubuntu3, `imagemagick` 8:6.9.12.98+dfsg1-5.2build2, `webp` 1.3.2-0.4build3, `fonts-dejavu-core` 2.37-8, `fonts-liberation` 1:2.1.5-3, `fonts-noto-cjk` 1:20230817+repack1-3, `chromium` 156.0.8078.73-1xtradeb1.2404.1, `gnupg` 2.4.4-2ubuntu17.6, `software-properties-common` 0.99.49.4 |

The snapshot server speaks HTTPS only and the Ubuntu image holds no CA
certificates. The first two apt calls therefore skip the TLS check to fetch
`ca-certificates`; apt still verifies the archive signature on every index and
package, and every later call checks TLS.

A task's own `apt-get install` reads the same snapshot, because the sources
file is part of the base. `task-form.md` states how a task fixes the versions
of what it installs by other means.

The image digest of a built base is not fixed: two builds of the same
Dockerfile install the same packages and still differ in file timestamps, so
their digests differ. Naming a base by digest requires one built copy in a
registry, which the repository does not provide yet.

## Why these choices

**Ubuntu 24.04 LTS.** It is the Linux release vendors of professional software
list most often together with 22.04, it is supported until May 2029 where
22.04 ends in May 2027, and it is the image `harbor tasks init` writes into a
new task. Programs that support Red Hat releases only (several EDA and
simulation suites) need a base of their own; none exists yet.

**XFCE on Xvfb.** This is the desktop Harbor's `computer-1` agent starts, on
display `:1`. The base installs it and does not start it: the agent's harness
does, so the verifier's container has no desktop running.

**Chromium from `ppa:xtradeb/apps`.** `computer-1` opens `/usr/bin/chromium`
at start. Ubuntu's own `chromium-browser` and `firefox` packages install a
snap, and a snap does not run in a container; the PPA ships a `.deb` with the
launcher at that path.

**linux/amd64 for reported results.** Many professional programs ship for
x86-64 only. The bases also build for linux/arm64, which is enough to write and
admit a task whose programs exist for both. On an ARM host, pass
`--platform linux/amd64` to build the x86-64 images under emulation; there the
`/usr/bin/chromium` launcher refuses to start, because it reads the host's CPU
flags from `/proc/cpuinfo`, while `/usr/lib/chromium/chromium` runs.

## Changing a base

A change to `bases/linux/Dockerfile` changes every task. Raise `BASE_REVISION`
in `frontierwork/spec.py` in the same change, update the `FROM` line of the
scaffold, the example and every task, and run `admit --docker` on each task
again. `validate` refuses a task whose `FROM` names an older revision.

To move to newer packages, set `APT_SNAPSHOT` to a later instant, build, and
replace each version apt reports as not found with the one the new snapshot
holds (`apt-cache policy <package>` inside the image prints it).

## Checked

Built natively on linux/arm64 with Docker 28.3.3. In `linux-desktop`, Chromium
opened a window under Xvfb and XFCE with the network disabled. On these bases
the format example passed `admit --docker`, Harbor's `oracle` agent scored 1
and `nop` scored 0, and a two-step desktop task driven through `xdotool` and
through the shell passed both steps. A task image that installs two more
packages with `apt-get install` received the versions the snapshot holds.

The x86-64 images have been built and run under emulation only. That build
installed the same package versions as the linux/arm64 build.
