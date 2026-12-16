"""Build a Windows x64 VSIX with the official CPython embeddable distribution."""
import hashlib
import io
import json
import os
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

folder = Path(__file__).resolve().parent
package = json.loads((folder / "package.json").read_bytes())
manifest = f"""<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">
  <Metadata>
    <Identity TargetPlatform="win32-x64" Language="en-US" Id="{package['name']}" Version="{package['version']}" Publisher="{package['publisher']}"/>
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
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Content.Details" Path="extension/README.md" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Content.License" Path="extension/LICENSE.txt" Addressable="true"/>
  </Assets>
</PackageManifest>"""
types = """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="vsixmanifest" ContentType="text/xml"/>
  <Default Extension="json" ContentType="application/json"/>
  <Default Extension="js" ContentType="application/javascript"/>
  <Default Extension="md" ContentType="text/markdown"/>
  <Default Extension="py" ContentType="text/plain"/>
  <Default Extension="exe" ContentType="application/octet-stream"/>
  <Default Extension="pyd" ContentType="application/octet-stream"/>
  <Default Extension="dll" ContentType="application/octet-stream"/>
  <Default Extension="_pth" ContentType="text/plain"/>
  <Default Extension="zip" ContentType="application/zip"/>
  <Default Extension="cat" ContentType="application/octet-stream"/>
  <Default Extension="txt" ContentType="text/plain"/>
</Types>"""
files = {"extension.vsixmanifest": manifest.encode(), "[Content_Types].xml": types.encode(),
         "extension/LICENSE.txt": (folder.parent / "LICENSE").read_bytes()}
for name in ("package.json", "extension.js", "report.js", "windows.js", "windows.py", "README.md"):
    files["extension/" + name] = (folder / name).read_bytes()

runtime = Path(os.environ.get("CUSTODIAN_RUNTIME", folder / "python-3.13.12-embed-amd64.zip")).read_bytes()
if hashlib.sha256(runtime).hexdigest() != "76f238f606250c87c6beac75dccd35ee99070a13490555936abb6cb64ecce3d0":
    raise SystemExit("Unexpected Windows runtime digest")
with ZipFile(io.BytesIO(runtime)) as embedded:
    for name in embedded.namelist():
        files["extension/runtime/" + name] = embedded.read(name)

with ZipFile(f"{package['name']}-{package['version']}-win32-x64.vsix", "x") as archive:
    for name, content in files.items():
        entry = ZipInfo(name)
        entry.create_system = 3
        entry.external_attr = 0o100644 << 16
        archive.writestr(entry, content, compress_type=ZIP_DEFLATED)
