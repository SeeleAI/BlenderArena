import pathlib,hashlib,json,sys
root=pathlib.Path(sys.argv[1]); expected=json.loads(pathlib.Path(sys.argv[2]).read_text())
actual={}
assert root.is_dir()
assert sorted(p.name for p in root.parent.iterdir())==[root.name]
for p in root.rglob('*'):
 if p.is_symlink():
  assert (p==root/'output' and p.resolve()==pathlib.Path('/app/output')) or (p==root/'result' and p.resolve()==pathlib.Path('/app/output/result')),str(p)
 elif p.is_file(): actual[p.relative_to(root).as_posix()]=hashlib.sha256(p.read_bytes()).hexdigest()
assert actual==expected,'public file hashes differ'
for p in pathlib.Path('/app').rglob('*'):
 assert p.name.lower() not in {'private','evaluator','metadata','ground_truth.blend','construction_summary.json'},str(p)
for s in ['/tests/fixture','/tests/case.json','/var/run/docker.sock']:
 assert not pathlib.Path(s).exists(),s
print(json.dumps({'passed':True,'public_files':len(actual),'private_visible':False}))
