"""Create a deterministic VSIX from the compiled scanner and platform cursor."""
import json
import os
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

folder = Path(__file__).resolve().parent
package = json.loads((folder / "package.json").read_bytes())
target = os.environ.get("CUSTODIAN_TARGET", "win32-x64")
if target not in ("win32-x64", "linux-x64", "darwin-arm64", "darwin-x64", "linux-arm64"):
    raise SystemExit("Unknown target")
helper = "list.exe" if target == "win32-x64" else "list"
manifest = f"""<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">
  <Metadata>
    <Identity TargetPlatform="{target}" Language="en-US" Id="{package['name']}" Version="{package['version']}" Publisher="{package['publisher']}"/>
    <DisplayName>{package['displayName']}</DisplayName>
    <Description xml:space="preserve">{package['description']}</Description>
    <Categories>Other</Categories>
    <GalleryFlags>Private</GalleryFlags>
    <Properties>
      <Property Id="Microsoft.VisualStudio.Code.Engine" Value="{package['engines']['vscode']}"/>
      <Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="ui"/>
    </Properties>
    <License>extension/LICENSE.txt</License>
  </Metadata>
  <Installation><InstallationTarget Id="Microsoft.VisualStudio.Code"/></Installation>
  <Dependencies/>
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Services.Icons.Default" Path="extension/icon.png" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Content.Details" Path="extension/README.md" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Content.License" Path="extension/LICENSE.txt" Addressable="true"/>
  </Assets>
</PackageManifest>"""
types = f"""<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="vsixmanifest" ContentType="text/xml"/>
  <Default Extension="json" ContentType="application/json"/>
  <Default Extension="png" ContentType="image/png"/
  <Default Extension="js" ContentType="application/javascript"/>
  <Default Extension="md" ContentType="text/markdown"/>
  <Override PartName="/extension/dist/{helper}" ContentType="application/octet-stream"/>
  <Default Extension="txt" ContentType="text/plain"/>
</Types>"""
files = {"extension.vsixmanifest": manifest.encode(), "[Content_Types].xml": types.encode(),
         "extension/LICENSE.txt": (folder.parent / "LICENSE").read_bytes()}
for name in ("package.json", "icon.png", "extension.js", "report.js", "folder.js", "diagnostics.js", "dist/scanner.js", "README.md"):
    files["extension/" + name] = (folder / name).read_bytes()

binary = (folder / "dist" / target / helper).read_bytes()
if not binary.startswith({"win32": b"MZ", "linux": b"\x7fELF", "darwin": b"\xcf\xfa\xed\xfe"}[target.split("-")[0]]):
    raise SystemExit("Wrong binary format")
files["extension/dist/" + helper] = binary

with ZipFile(f"{package['name']}-{package['version']}-{target}.vsix", "x") as archive:
    for name, content in files.items():
        entry = ZipInfo(name)
        entry.create_system = 3
        entry.external_attr = (0o100755 if name.endswith("/" + helper) else 0o100644) << 16
        archive.writestr(entry, content, compress_type=ZIP_DEFLATED)
