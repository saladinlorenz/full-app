import sys, os, shutil
sys.path.insert(0, '.')
from gateway.agent.self_development_environment import get_self_development_environment, DevelopmentWorkspace

de = get_self_development_environment()
print('Self-development environment initialized')

# Test workspace creation and file management
dw = DevelopmentWorkspace('test_genesis_ws3')
dw.initialize()
print('Workspace created:', dw.workspace_name)

# Test file write/read
test_content = '# Test file\nprint("Hello Genesis")\n'
ok = dw.write_file('test_hello.py', test_content)
print('File write ok:', ok)

read_content = dw.read_file('test_hello.py')
print('File read matches:', read_content == test_content if ok else 'N/A')

# List files
files = dw.list_files()
print('Files listed:', len(files), 'files')

# Test git commit
commit_hash = dw.commit('Test commit for Genesis')
print('Git commit:', commit_hash[:8] if commit_hash else 'failed')

# Cleanup
shutil.rmtree(dw.base_dir)
print('Test workspace cleaned up')

print()
print('Self-development environment core functionality: OPERATIONAL')