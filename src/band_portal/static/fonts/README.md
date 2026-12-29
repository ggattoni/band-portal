# Instrument Sans

`InstrumentSans.woff2` is a subset of `ofl/instrumentsans/InstrumentSans[wdth,wght].ttf` from [Google Fonts](https://github.com/google/fonts), under the SIL Open Font License in `OFL.txt`.

- Upstream revision: [`830874326c27dfb33a81dc98b5476bd05a961fe6`](https://github.com/google/fonts/tree/830874326c27dfb33a81dc98b5476bd05a961fe6/ofl/instrumentsans), of 2 December 2026
- Retrieved: 24 December 2026
- SHA-256 of the original: `b24f1812584816958afcf22e22d08e44318c5e51651e25d2438efdde389b33b1`

To rebuild it:

```bash
uvx --with brotli --from fonttools pyftsubset 'InstrumentSans[wdth,wght].ttf' \
  --unicodes='U+0000-00FF,U+0100-017F,U+2010-2026,U+20AC,U+2190-2193,U+2122' \
  --flavor=woff2 --layout-features='*' --output-file=InstrumentSans.woff2
```
