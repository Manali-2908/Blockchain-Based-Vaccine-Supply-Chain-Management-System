from web3 import Web3
import mysql.connector
import json

RPC = "http://127.0.0.1:8545"
PRIVATE_KEY = "YOUR_ADMIN_KEY"
CONTRACT_ADDRESS = "0x982Adf986d0C6479C7f631Ba9CD1D0cA5f16d977"

# Load ABI
with open("artifacts/VaccineSupplyChain.json") as f:
    abi = json.load(f)["abi"]

w3 = Web3(Web3.HTTPProvider(RPC))
acct = w3.eth.account.from_key(PRIVATE_KEY)
contract = w3.eth.contract(CONTRACT_ADDRESS, abi=abi)

# Connect MySQL
con = mysql.connector.connect(
    host="localhost", user="root", password="", database="vaccine_chain"
)
cur = con.cursor(dictionary=True)

cur.execute("SELECT * FROM vaccine_batches")
batches = cur.fetchall()

for b in batches:
    try:
        print("Minting batch:", b['id'])
        func = contract.functions.mintBatch(b['id'], b['batch_no'], b['quantity'])
        nonce = w3.eth.get_transaction_count(acct.address)
        tx = func.build_transaction({
            "from": acct.address,
            "nonce": nonce,
            "gas": 6000000,
            "gasPrice": w3.to_wei("2","gwei")
        })
        signed = w3.eth.account.sign_transaction(tx, PRIVATE_KEY)
        tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
        print("Tx:", tx_hash.hex())
    except Exception as e:
        print("Error:", e)

cur.close(); con.close()
