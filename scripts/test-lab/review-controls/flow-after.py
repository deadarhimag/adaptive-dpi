"""Sensitivity probe of the test callback, not a mutation of production code."""
import pathlib,sys,types,unittest
p=pathlib.Path(sys.argv[1]).resolve()/'scripts/tests/test_transport_contract_research.py'
src=p.read_text(encoding='utf-8')
variants=[
    ('repeat every exchange', '            attempts["forward"] += 1\n',
     '            admission(1, 12, "service.example")\n            attempts["forward"] += 1\n', 'decisions must be taken only at admission'),
    ('misroute accepted socket', 'listener = special_endpoint if flow.route == "separate" and not shared else ordinary_endpoint',
     'listener = special_endpoint if not shared else ordinary_endpoint', 'AssertionError'),
]
for label,marker,mutation,expected in variants:
    assert src.count(marker)==1
    m=types.ModuleType('independent_mutation');m.__file__=str(p);exec(compile(src.replace(marker,mutation),str(p),'exec'),m.__dict__)
    result=unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite([m.TransportModelTest('test_flow_decision_is_paid_once_and_ordinary_transfer_survives_saturation')]))
    assert len(result.failures)==1 and expected in result.failures[0][1] and not result.errors
    print(label+' rejected',flush=True)
