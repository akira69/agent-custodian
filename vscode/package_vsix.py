"""Create a deterministic VSIX from the compiled TypeScript scanner."""
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

folder = Path(__file__).resolve().parent
package = json.loads((folder / "package.json").read_bytes())
manifest = f"""<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">
  <Metadata>
    <Identity Language="en-US" Id="{package['name']}" Version="{package['version']}" Publisher="{package['publisher']}"/>
    <DisplayName>{package['displayName']}</DisplayName>
    <Description xml:space="preserve">{package['description']}</Description>
    <Categories>Other</Categories>
    <Tags>{",".join(package["keywords"])}</Tags>
    <GalleryFlags>Public</GalleryFlags>
    <Properties>
      <Property Id="Microsoft.VisualStudio.Code.Engine" Value="{package['engines']['vscode']}"/>
      <Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="ui"/>
      <Property Id="Microsoft.VisualStudio.Code.ExecutesCode" Value="true"/>
      <Property Id="Microsoft.VisualStudio.Services.Links.Source" Value="{package['repository']['url']}"/>
      <Property Id="Microsoft.VisualStudio.Services.Links.GitHub" Value="{package['repository']['url']}"/>
      <Property Id="Microsoft.VisualStudio.Services.Links.Support" Value="{package['bugs']['url']}"/>
      <Property Id="Microsoft.VisualStudio.Services.Links.Learn" Value="{package['homepage']}"/>
    </Properties>
    <License>extension/LICENSE.txt</License>
    <Icon>extension/icon.png</Icon>
  </Metadata>
  <Installation><InstallationTarget Id="Microsoft.VisualStudio.Code"/></Installation>
  <Dependencies/>
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Services.Icons.Default" Path="extension/icon.png" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Content.Details" Path="extension/README.md" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Content.Changelog" Path="extension/CHANGELOG.md" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Content.License" Path="extension/LICENSE.txt" Addressable="true"/>
  </Assets>
</PackageManifest>"""
types = """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="vsixmanifest" ContentType="text/xml"/>
  <Default Extension="json" ContentType="application/json"/>
  <Default Extension="png" ContentType="image/png"/>
  <Default Extension="html" ContentType="text/html"/>
  <Default Extension="css" ContentType="text/css"/>
  <Default Extension="js" ContentType="application/javascript"/>
  <Default Extension="md" ContentType="text/markdown"/>
  <Default Extension="txt" ContentType="text/plain"/>
  <Default Extension="py" ContentType="text/x-python"/>
</Types>"""
files = {"extension.vsixmanifest": manifest.encode(), "[Content_Types].xml": types.encode(),
         "extension/LICENSE.txt": (folder.parent / "LICENSE").read_bytes(),
         "extension/CHANGELOG.md": (folder.parent / "CHANGELOG.md").read_bytes()}
for name in ("dashboard.html", "queue.html", "queue.css", "queue.js"):
    files["extension/" + name] = (folder.parent / "skills/cleanup/scripts" / name).read_bytes()
for name in ("worker_roots.py", "multica_setup.py"):
    files["extension/setup/" + name] = (folder.parent / "skills/cleanup/scripts" / name).read_bytes()
for name in ("package.json", "multica.js", "multica_bridge.py", "icon.png", "extension.js", "activity.js", "gitChecks.js", "gitCleanup.js", "evidence.js", "artifacts.js", "recycle.js", "approval.js", "receipt.js", "runs.js", "offline.js", "plan.js", "recovery.js", "restoreReview.js", "verifyRecovery.js", "dist/recoverySelection.js", "report.js", "folder.js", "diagnostics.js", "explorer.js", "dashboard.js", "discovery.js", "dist/inventory.js", "dist/repositories.js", "dist/scanner.js", "dist/scanSession.js", "README.md"):
    files["extension/" + name] = (folder / name).read_bytes()

with ZipFile(f"{package['name']}-{package['version']}.vsix", "x") as archive:
    for name, content in files.items():
        entry = ZipInfo(name)
        entry.create_system = 3
        entry.external_attr = 0o100644 << 16
        archive.writestr(entry, content, compress_type=ZIP_DEFLATED)
