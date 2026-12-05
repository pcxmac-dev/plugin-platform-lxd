# Licence

What you may do with this repository's code, and what the parts of it that are not Liminal's ask of you.

## This repository's code

Everything in this repository that Liminal's authors wrote (its code, tests, test data and documents: all of it but
what the next section names) is under the BSD Zero Clause License (0BSD, SPDX `0BSD`). Its full text is in
[LICENSE](LICENSE). In short: you may use, copy, change and pass it on for any purpose, with or without a fee, with no
conditions at all, not even keeping a notice. It comes with no warranty of any kind.

The copyright holder may release future versions under a stricter licence. Every version already released stays under
0BSD for good: what you have under 0BSD, you keep under 0BSD. Contributions from outside are accepted only under 0BSD,
on terms that keep that freedom for the holder.

## Third-party parts in this repository

None. The files in `tests/recorded` are Incus, LXD and LXC outputs in the shape their clients print them, recorded or
written for the tests (names and numbers only); they are Liminal's, under 0BSD.

The plugin names its icon (`lxd`, LXD's cube of small cubes); the drawing is in liminal-libs' `icons.js`, not here, and
liminal-libs' LICENSE.md says what applies to makers' marks drawn as icons (each maker's trademark rules: a mark names
the product and implies no endorsement).

## Dependencies (installed, not included)

What pip installs with this package. None of it is in this repository.

- **liminal-libs** (`>=1.116.5`, pcxmac-dev/liminal-libs): Liminal's own library, under 0BSD (decision D21). Its own
  dependencies and their licences are listed in its LICENSE.md.

For the tests only (the `dev` extra, never installed with the plugin): pytest (MIT). The CI workflow
(`.github/workflows/ci.yml`) runs on GitHub with GitHub's `actions/checkout` and `actions/setup-python` (both MIT):
build-time only, never shipped.

All of these are notice-only at most: whoever redistributes one of them keeps its licence and copyright notices with it.
None asks more than that.

## Software and services it drives

- **Incus** (Apache-2.0), **LXD** (AGPL-3.0) or **classic LXC** (LGPL-2.1-or-later for most files, by their own
  headers): their command lines (`incus`, `lxc`, `lxc-ls`, `lxc-start`, `lxc-snapshot`...) run with JSON output,
  whichever you installed from your distribution (the plugin only names the command). AGPL's conditions concern changing
  LXD and serving it to others, which Liminal does not do.
- **lxcfs** (its licence UNKNOWN, to check) and the daemons' services: only their state is read, and a stopped one is
  started when you ask.
- **For the services it runs**: one system container, `liminal-oci`, made from `images:debian/13` (Incus) or
  `ubuntu:24.04` (LXD), whose distribution packages carry their own licences (mixed, partly GPL); inside it, Docker's
  packages `docker-ce`, `docker-ce-cli` and `containerd.io` (Apache-2.0), installed by apt from download.docker.com. On
  the `incus-oci` route, skopeo and umoci on the host (both Apache-2.0) fetch each service's OCI image by its digest;
  each image is named, with its licence, by the plugin that asks for the service.
- **Your distribution's own tools**: systemd's `systemctl` or OpenRC's and the SysV scripts, and `sudo -n`. They come
  under your distribution's licences.

None of this is in this repository or shipped by Liminal. You install each program (or the plugin installs it on your
click, from its maker's own servers) and you accept its licence or terms yourself. Liminal runs it as a separate program
and talks to it over its command line, its API or its files, so its licence places no condition on Liminal's code.
Conditions would apply only to whoever passes that software itself on to others, for example in an installer or a disk
image.

Liminal's master licence summary: https://github.com/pcxmac-dev/liminal/blob/main/LICENSES.md
