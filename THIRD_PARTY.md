# Third-party work

Other SolidWorks MCP servers this project learned from in December 2026, and
what came from each.

| Project | Licence | What was taken |
|---|---|---|
| [andrewbartels1/SolidworksMCP-python](https://github.com/andrewbartels1/SolidworksMCP-python) | MIT | Which SolidWorks calls, selection marks and argument orders the drawing, sheet-metal, component-pattern and exploded-view tools need; the edge-flange recipe; the ideas of naming, grouping and rolling back features, configurations, and API lookup |
| [vespo92/SolidworksMCP-TS](https://github.com/vespo92/SolidworksMCP-TS) | MIT | The ideas of batch export, geometry check, draft analysis, custom properties and running a macro |
| [alisamsam/Solidworks-MCP](https://github.com/alisamsam/Solidworks-MCP) | MIT | The idea of setting the document's units |
| [eyfel/mcp-server-solidworks](https://github.com/eyfel/mcp-server-solidworks) | AGPL-3.0 | No code, and its source was not read. Its README names the goal of turning 2D drawings into parts; `import_dxf_sketch` and `dxf.py` were written from the public DXF format |

The tools were written anew for this project's session, checks and tests. Where
they follow the MIT-licensed code closely, its licence applies:

## SolidworksMCP-python

```text
MIT License

Copyright (c) 2025 ESPO Corporation

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## SolidworksMCP-TS

The same text as above.

## alisamsam/Solidworks-MCP

```text
MIT License

Copyright (c) 2026 Samsaam Ali Baig

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
