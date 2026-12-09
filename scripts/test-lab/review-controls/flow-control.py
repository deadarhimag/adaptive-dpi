"""Sensitivity probe of the test callback, not a mutation of production code."""
import pathlib,sys,types,unittest
p=pathlib.Path(sys.argv[1]).resolve()/'scripts/tests/test_transport_contract_research.py'; src=p.read_text(); marker='            attempts["forward"] += 1\n'; assert src.count(marker)==1
mutated=src.replace(marker,'            admission(1, 12, "service.example")\n'+marker)
m=types.ModuleType('independent_mutation');m.__file__=str(p);exec(compile(mutated,str(p),'exec'),m.__dict__)
result=unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite([m.TransportModelTest('test_flow_decision_is_paid_once_and_ordinary_transfer_survives_saturation')]))
print('mutation of test callback: extra admission for all 512 exchanges accepted',result.wasSuccessful()); assert result.wasSuccessful()
