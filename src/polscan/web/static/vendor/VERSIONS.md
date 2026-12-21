# Vendored front-end files

Taken unchanged from the packages' `dist` folders on `registry.npmjs.org`
(`npm pack <package>@<version>`, tarball integrity checked against the
registry's `dist.integrity`). Do not edit these files; replace them with a
newer build from the same place and update this table.

| File | Package | Version | Source in tarball | SHA-256 |
| - | - | - | - | - |
| `htmx.min.js` | `htmx.org` | 2.0.11 | `package/dist/htmx.min.js` | `d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717` |
| `chart.umd.js` | `chart.js` | 4.6.3 | `package/dist/chart.umd.js` | `7d1d695f6f0837c5e13dbda1b4935096bd75dd5de766104b0585a41dce46a67b` |

Tarball integrity (npm `dist.integrity`):

- `htmx.org@2.0.11`: `sha512-Thx/WtpeOQqSrqBCw/A1cwGJGg4UrVa3+sW0GmrM3p4gJgO89ecH4qtbnyzDDWFvBTqjnIMCgELTNt636dtamA==`
- `chart.js@4.6.3`: `sha512-KbF9XJ3USE/eqhh5yNJh5fNIu/yDtVabYaNk2SueG86wpmN4XPAp+EAiOsTMQWdvnhUEDfvqd3RJuM37cWEKXg==`

`chart.umd.js` ends with a `sourceMappingURL` comment; the map file is not
vendored, so browser developer tools report it missing. That is harmless.

Check: `cd src/polscan/web/static/vendor && sha256sum htmx.min.js chart.umd.js`

Licenses: `chart.js` is MIT, `htmx.org` is 0BSD. The texts are in
`LICENSES.md` next to this file.
