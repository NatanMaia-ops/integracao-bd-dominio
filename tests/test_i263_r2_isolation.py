import importlib.util
import ipaddress
import tomllib
from pathlib import Path
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
from i263_r2_isolation import address_plan,configs,ZONES
sys.path.insert(0,str(ROOT/"scripts/homologacao"))
from i263_r2_clone import inventory

class R2Tests(unittest.TestCase):
    def test_subnets_unique_and_disjoint(self):
        plan=address_plan(["10.252.1.0/24","172.16.0.0/12"])
        self.assertEqual(set(plan),set(ZONES))
        nets=[ipaddress.ip_network(x["subnet"]) for x in plan.values()]
        self.assertTrue(all(not n.overlaps(ipaddress.ip_network("10.252.1.0/24")) for n in nets))
        self.assertTrue(all(not n.overlaps(m) for i,n in enumerate(nets) for m in nets[i+1:]))
        for v in plan.values():
            for k in ("first","second","third"):
                self.assertIn(ipaddress.ip_address(v[k]),ipaddress.ip_network(v["subnet"]))
    def test_no_free_subnet(self):
        with self.assertRaisesRegex(ValueError,"NO_FREE"):
            address_plan(["10.252.0.0/16"])
    def test_gateway_only_trusts_edge_proxy(self):
        plan=address_plan([])
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);configs(p,plan)
            content=(p/"gateway.conf").read_text()
            self.assertIn("allow "+plan["edge"]["first"]+";",content)
            self.assertIn("deny all;",content)
            self.assertIn("proxy_set_header Forwarded \"\";",content)
            self.assertIn("proxy_set_header X-Forwarded-Proto https;",content)
            self.assertIn("http://"+plan["web"]["second"]+":8000",content)
            self.assertIn("http://"+plan["receiver"]["second"]+":8001",content)
            cfg=tomllib.loads((p/"traefik.toml").read_text())
            self.assertIn("tls",cfg["http"]["routers"]["ibd"])
            self.assertEqual(cfg["http"]["services"]["ibd"]["loadBalancer"]["servers"],
                             [{"url":"http://"+plan["edge"]["second"]+":8080"}])
            with self.assertRaises(FileExistsError): configs(p,plan)
    def test_inventory_detects_changed_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp); f=p/"file"; f.write_bytes(b"a")
            before=inventory(p);f.write_bytes(b"b")
            self.assertNotEqual(before,inventory(p))
    @unittest.skipIf(sys.platform=="win32","POSIX symlink fixture")
    def test_symlink_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);(p/"link").symlink_to(p)
            with self.assertRaisesRegex(ValueError,"NONREGULAR"): inventory(p)
    @unittest.skipIf(sys.platform=="win32","POSIX hardlink fixture")
    def test_hardlink_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);(p/"file").write_bytes(b"test");(p/"hard").hardlink_to(p/"file")
            with self.assertRaisesRegex(ValueError,"HARDLINK"): inventory(p)

if __name__=="__main__":
    unittest.main()
