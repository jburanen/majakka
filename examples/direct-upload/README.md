# Direct uploads

An example plugin with a server of its own. Files go from the browser straight to that server, so they can be larger than
what Majakka takes (210 MB for one request).

- [majakka_upload_example](majakka_upload_example/__init__.py) is the plugin: a page with a form for files.
- [server.py](server.py) is the server, with Python's standard library only.

To try it, start the server where your browser can reach it, with the address at which you open Majakka:

```sh
python server.py --token CHANGEME-long-and-random --majakka http://localhost:8080
```

Copy `majakka_upload_example/` into the plugins volume of Majakka, or import it on the Plugins page. Then enter in its settings
where Majakka reaches the server, where browsers reach it (`http://localhost:8090` here), and the token. If you open Majakka
over HTTPS, the server needs HTTPS too, such as from a reverse proxy.

What your own server has to do is in [docs/plugins.md](../../docs/plugins.md#direct-uploads). The browser test of Majakka,
`tests/test_direct_uploads_browser.py`, uses these two as they are.
