from pathlib import Path
for role in ('vlm','delivery-vlm'):
    p = Path('/opt') / role / 'runtime.py'
    source = p.read_text(encoding='utf-8')
    assert source.count('\u662f') == source.count('\u5426') == (3 if role=='vlm' else 1)
    for value, en in [('\u662f','Yes'),('\u5426','No')]:
        source = source.replace('"%s"' % value, '"%s"' % en)
        source = source.replace("'%s' if" % value, "'%s' if" % en)
        source = source.replace("else '%s'" % value, "else '%s'" % en)
        source = source.replace(value, ascii(value)[1:-1])
    assert source.count('Yes') and source.count('No')
    compile(source, str(p), 'exec')
    p.write_text(source,encoding='utf-8')
