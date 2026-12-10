"""Check existing workflow database credentials without disclosing identities or secrets.
Only permit the approved migration when both accounts explicitly have the
necessary database-scoped roles. No database writes in this preflight.
"""
import os,json,sys
from pymongo import MongoClient
def check():
    result=[]
    for uri_key,db_key in [("SERIES_MONGO_URI","SERIES_DB"),("SERIES_MONGO_URI_2","SERIES_DB_2")]:
        uri=os.environ.get(uri_key)
        name=os.environ.get(db_key) or os.environ.get("SERIES_DB") or "seriesbot"
        if not uri:
            result.append(False);continue
        try:
            with MongoClient(uri,serverSelectionTimeoutMS=15000) as client:
                info=client[name].command({"connectionStatus":1}).get("authInfo",{})
                roles=info.get("authenticatedUserRoles",[])
                ok=any((x.get("role") in ("readWrite","dbOwner") and x.get("db")==name) or (x.get("role") in ("readWriteAnyDatabase","atlasAdmin","root") and x.get("db")=="admin") for x in roles)
                result.append(bool(ok))
        except Exception:
            result.append(False)
    print("WORKFLOW_WRITE_PERMISSION_PREFLIGHT",json.dumps({"primary":result[0],"secondary":result[1],"database_writes":0}),flush=True)
    if not all(result):raise SystemExit("The workflow credentials are not verified for catalogue writes. No migration attempted.")
if __name__=="__main__":check()
