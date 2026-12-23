import httpx
import sys
sys.path.insert(0, '.')

B = 'http://127.0.0.1:8000'
c = httpx.Client(base_url=B, timeout=120.0)

# Test ACOS status first
r = c.get('/acos/status')
print('ACOS status: %d' % r.status_code)

# Test introspection status
r = c.get('/introspection/status')
print('Introspection status: %d' % r.status_code)
if r.status_code == 500:
    print('Response text: %s' % r.text)
else:
    print('Response: %s' % r.text[:200])

# Test skill acquisition analyze
r = c.get('/skill-acquisition/analyze?objective=extract+text+from+PDF')
print('Skill analyze: %d' % r.status_code)
if r.status_code == 500:
    print('Response text: %s' % r.text)
else:
    print('Response: %s' % r.text[:200])