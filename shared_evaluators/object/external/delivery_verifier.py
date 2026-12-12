from pathlib import Path
import hashlib,json
def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def write(path,data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(data,ensure_ascii=True,indent=2)+"\n")
def clean_png(source,target):
    from PIL import Image
    source=Path(source);target=Path(target)
    if source.is_symlink():raise ValueError("Unsafe PNG source")
    with Image.open(source) as original:
        image=original.convert("RGB");image.thumbnail((1024,1024))
        clean=Image.new("RGB",image.size);clean.paste(image)
        target.parent.mkdir(parents=True,exist_ok=True);clean.save(target,format="PNG")
