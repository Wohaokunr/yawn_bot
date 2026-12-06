# Third-Party Notices

YawnBot includes or redistributes third-party components under their own licenses.
This file records components that need an explicit top-level redistribution notice.
Ordinary package dependencies generally retain their own package metadata and license
files in the installed runtime environment; documented exceptions are called out
below.

## ZCOOL KuaiLe

The WebUI uses `@fontsource/zcool-kuaile`, which redistributes the ZCOOL KuaiLe
font files.

- Copyright: 2018 The ZCOOL KuaiLe Project Authors
- License: SIL Open Font License 1.1
- License copy: `third_party_licenses/ZCOOL-KuaiLe-OFL-1.1.txt`

The bundled font remains under OFL-1.1; YawnBot's Apache-2.0 license does not
replace the font's license.

## Nunito

The WebUI uses `@fontsource-variable/nunito`, which redistributes the Nunito
variable font files.

- Copyright: 2014 The Nunito Project Authors
- License: SIL Open Font License 1.1
- License copy: `third_party_licenses/Nunito-OFL-1.1.txt`

The bundled font remains under OFL-1.1; YawnBot's Apache-2.0 license does not
replace the font's license.

## nonebot-plugin-htmlkit 0.1.0rc5

YawnBot redistributes `nonebot-plugin-htmlkit==0.1.0rc5` in its published Python
runtime environment. Upstream documents the Python package code as MIT and the
native `core` extension as LGPL-3.0-or-later.

The published wheel contains `nonebot_plugin_htmlkit/core.abi3.so`, while its
wheel license metadata includes only the root MIT license. YawnBot therefore
adds the LGPL-3.0 and GPL-3.0 license texts to the container image under
`/app/third_party_licenses/` from Debian's standard common-license files.

For corresponding-source availability, published YawnBot images also contain
the exact PyPI source distribution at:

`/app/third_party_sources/nonebot_plugin_htmlkit-0.1.0rc5.tar.gz`

YawnBot GitHub Releases attach the same source archive and include its digest in
`SHA256SUMS.txt`.

- Python license copy: `third_party_licenses/nonebot-plugin-htmlkit-MIT.txt`
- Native core license: LGPL-3.0-or-later
- Exact upstream release commit: `ff270a627280dfc4e88b38ed465dee5bdc7d984f`
- Exact upstream source archive: `nonebot_plugin_htmlkit-0.1.0rc5.tar.gz`
- Source archive SHA256: `5c9fc3ed1d1cbf95711006761d19e7a1dc0d0e8b7989c2e806a2bff3aeff7b17`
- Upstream source repository: `https://github.com/nonebot/plugin-htmlkit`
- Native provenance record: `third_party_licenses/nonebot-plugin-htmlkit-native-provenance.md`

The exact upstream release records its litehtml submodule at commit
`2fcc6f567cca06d6682ffab3868632c4d9fcc673`.

## litehtml

The HTMLKit native renderer includes litehtml at the exact commit listed above.

- Copyright: 2013 Yuri Kobets (tordex)
- License: BSD-3-Clause
- License copy: `third_party_licenses/litehtml-BSD-3-Clause.txt`

## text-unidecode

`text-unidecode` is a transitive runtime dependency. Upstream offers it under
either GPL/GPLv2+ or the Artistic License. YawnBot redistributes the unmodified
package under the Artistic License option supplied by upstream; the installed
package's own license file remains in its Python distribution metadata.

## certifi and tqdm

These runtime packages expose MPL-related license metadata (`certifi`: MPL-2.0;
`tqdm==4.70.0`: MPL-2.0 AND MIT). YawnBot does not modify or relicense either
package.

The reviewed `certifi==2026.11.20` wheel retains its standalone license file
in `certifi-2026.11.20.dist-info/licenses/LICENSE` and declares MPL-2.0 in the
package metadata. The audit remains pinned to this exact version.

- certifi upstream source: `https://github.com/certifi/python-certifi/tree/bf6a4859116b0cba96673893e394298bbe529b1f`
- Exact source archive: `certifi-2026.11.20.tar.gz`, from `https://pypi.org/project/certifi/2026.11.20/#files`
- Source archive SHA256: `af1cb240a8133f105aa52684a3a3258339d7f2fd0bd4e2812698ff5cf5588c4e`

The `tqdm==4.70.0` wheel does not include a separate `LICENSE`/`COPYING` file,
but it does ship the reviewed license expression in package metadata and its
unmodified Python sources are redistributed in `/app/.venv`. YawnBot therefore
records this exception here and pins the reviewed `tqdm` version/license
expression in `tools/license_audit.py`; a future version or expression change
fails the compliance check until it is reviewed again.

- tqdm upstream source: `https://github.com/tqdm/tqdm`

## cookiecutter and nonestorage

Some Python metadata scanners report these packages as `UNKNOWN`, so YawnBot
records the manual review explicitly:

- `cookiecutter`: BSD-3-Clause/BSD-family upstream licensing.
- `nonestorage`: MIT; upstream license copyright 2024 NoneBot.

Their installed package metadata remains part of the runtime environment.

## Playwright browser payload

The runtime image contains the browser payload installed by Playwright under
`/ms-playwright`. YawnBot does not strip the upstream license/credits files.
The verified Playwright 1.62.0 payload includes, among other notices:

- Chrome Headless Shell `LICENSE.headless_shell`
- FFmpeg `COPYING.LGPLv2.1`
- Widevine CDM `LICENSE`

See `third_party_licenses/README.md` for the redistribution layout and source
traceability notes.

## Optional local Telegram media image

The optional `deploy/docker/telegram-media.Dockerfile` installs the [Debian
FFmpeg package](https://packages.debian.org/trixie/ffmpeg) and its Debian
runtime dependencies, including the libopus and libx264 codecs. Debian's
per-package notices remain under `/usr/share/doc/<package>/copyright`.
This local derivative is not the published YawnBot image and is not used
by the sandbox service. Do not publish it without validating the notices
and corresponding-source obligations for the exact packaged versions.
