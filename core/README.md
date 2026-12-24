# confpapers-core

Optional native speed-ups for [confpapers](https://github.com/loevlie/confpapers): the near-identical title
matching behind `confpapers cited-by`, written in Rust and run on all CPU cores. Install it with
`pip install "confpapers[fast]"`; confpapers uses it automatically when it is installed and gives exactly the
same results without it. Set `CONFPAPERS_PURE=1` to turn it off.
