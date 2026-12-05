# Bundled resources for XunHub on Windows

XunHub source and its code adaptation notices are available in `LICENSE` and `THIRD_PARTY_NOTICES.md` at the installation root.

| Resource | Source and license |
| --- | --- |
| CPython 3.13.17 embedded distribution | [Python release](https://www.python.org/downloads/release/python-31317/). The Python license and notices are in `runtime/python/LICENSE.txt`. |
| Python dependencies | Installed from the public Windows requirements. Exact versions are in `licenses/PYTHON_DEPENDENCIES.txt`. Each distribution's included license and metadata are under `runtime/python/Lib/site-packages`. |
| .NET, Windows Desktop runtime, and WebView2 loader | [Microsoft .NET](https://github.com/dotnet/runtime), [Windows Desktop](https://github.com/dotnet/windowsdesktop), and [Microsoft WebView2](https://www.nuget.org/packages/Microsoft.Web.WebView2). The package license files and notices are under `licenses/`. |
| WebView2 Evergreen Bootstrapper | [Microsoft WebView2 redistribution](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution). Setup invokes the Microsoft bootstrapper only when the runtime is missing. |
| llama.cpp b12651 CPU build | [Official release](https://github.com/ggml-org/llama.cpp/releases/tag/b12651), MIT. The license is in `licenses/llama.cpp-LICENSE.txt`. Notices shipped with the CPU archive are in `runtime/llama/`. |
| Microsoft Visual C++ runtime (x64) | `msvcp140.dll`, `vcruntime140.dll`, and `vcruntime140_1.dll` from the [Microsoft Visual C++ Redistributable](https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist), bundled in `runtime/llama/` because llama.cpp links the dynamic MSVC runtime and Windows does not include it. Redistributed under the Microsoft Visual Studio license terms. |
| Qwen3.5-2B | [Original Qwen model](https://huggingface.co/Qwen/Qwen3.5-2B), Apache-2.0. The license is in `licenses/Qwen3.5-2B-LICENSE.txt`. |
| Qwen3.5-2B Q4_K_M GGUF | Unsloth's [quantized GGUF distribution](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/tree/f6d5376be1edb4d416d56da11e5397a961aca8ae), Apache-2.0. |
| NSIS installer runtime | [NSIS project](https://nsis.sourceforge.io/License). |
