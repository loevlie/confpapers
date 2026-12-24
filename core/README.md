# confpapers-core

Optional Rust extension for [confpapers](https://github.com/loevlie/confpapers). It matches OpenAlex records to
stored conference papers for `confpapers cited-by` and `confpapers references`, using every CPU core.

```sh
pip install confpapers-core
```

confpapers uses it when it is installed and gives identical results without it. Set `CONFPAPERS_PURE=1` to turn it
off. Wheels are built for Linux, macOS and Windows and cover Python 3.10 and newer.

Apache-2.0
