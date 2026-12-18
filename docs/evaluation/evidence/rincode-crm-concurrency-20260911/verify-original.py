"""Run the final regression tests against a frozen original production class.
Does not modify the working repository. All compilation takes place in a temp copy.
"""
from pathlib import Path
import json, os, shutil, subprocess, tempfile
root = Path('/Users/yuanzilin/Downloads/CRMAI/crm_agent_paw')
evidence = Path(__file__).resolve().parent
snapshot = Path(tempfile.mkdtemp(prefix='crm-rincode-original-'))
shutil.copy2(root / 'pom.xml', snapshot / 'pom.xml')
shutil.copytree(root / 'src', snapshot / 'src')
target = snapshot / 'src/main/java/com/crm/ai/ainative/wtable/JdbcWtableStore.java'
shutil.copy2(evidence / 'baseline/JdbcWtableStore.java', target)
env = dict(os.environ, JAVA_HOME='/Users/yuanzilin/Library/Java/JavaVirtualMachines/openjdk-21.0.1/Contents/Home')
cmd = ['mvn', '-o', '-B', '-ntp', '-DskipTests=false', '-Dtest=JdbcWtableStore*Test', 'test']
with (evidence / 'independent-original-with-new-tests.log').open('w') as log:
    result = subprocess.run(cmd, cwd=snapshot, env=env, stdout=log, stderr=subprocess.STDOUT)
(evidence / 'original-verification.json').write_text(json.dumps({'snapshot':str(snapshot),'command':cmd,'exitCode':result.returncode}, indent=2))
print('Original implementation test exit:', result.returncode, 'snapshot:', snapshot)
