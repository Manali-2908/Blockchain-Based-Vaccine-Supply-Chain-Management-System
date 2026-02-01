import json, os
from web3 import Web3
from solcx import compile_standard, install_solc

SOLC_VERSION = "0.8.20"
GANACHE_RPC = "http://127.0.0.1:8545"     # Ganache CLI
CHAIN_ID = 1337
PRIVATE_KEY = "0x6f1313062db38875fb01ee52682cbf6a8420e92bfbc578c5d4fdc0a32c50266f"
SOURCE_FILE = "VaccineSupplyChain.sol"
ARTIFACT_PATH = os.path.join("artifacts", "VaccineSupplyChain.json")

install_solc(SOLC_VERSION)

with open(SOURCE_FILE, "r", encoding="utf-8") as f:
    src = f.read()

compiled = compile_standard(
    {
        "language": "Solidity",
        "sources": {SOURCE_FILE: {"content": src}},
        "settings": {
            "remappings": ["@openzeppelin/=node_modules/@openzeppelin/"],
            "outputSelection": {"*": {"*": ["abi", "evm.bytecode"]}},
        },
    },
    solc_version=SOLC_VERSION,
)

contract_data = compiled["contracts"][SOURCE_FILE]["VaccineSupplyChain"]
abi = contract_data["abi"]
bytecode = contract_data["evm"]["bytecode"]["object"]

os.makedirs("artifacts", exist_ok=True)
artifact = {"contractName": "VaccineSupplyChain", "abi": abi, "bytecode": bytecode}
with open(ARTIFACT_PATH, "w", encoding="utf-8") as f:
    json.dump(artifact, f, indent=2)
print("Wrote artifact to:", ARTIFACT_PATH)

w3 = Web3(Web3.HTTPProvider(GANACHE_RPC))
if not w3.is_connected():
    raise SystemExit("Ganache CLI not running!")

account = w3.eth.account.from_key(PRIVATE_KEY)
my_addr = account.address
print("Using account:", my_addr)

VSC = w3.eth.contract(abi=abi, bytecode=bytecode)

nonce = w3.eth.get_transaction_count(my_addr)
# Pass admin to constructor
tx = VSC.constructor(my_addr).build_transaction({

    "chainId": CHAIN_ID,
    "from": my_addr,
    "nonce": nonce,
    "gas": 6000000,
    "gasPrice": w3.to_wei("2", "gwei"),
})

signed = w3.eth.account.sign_transaction(tx, PRIVATE_KEY)
tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
print("Deploy tx hash:", tx_hash.hex())

print("Waiting for receipt...")
receipt = w3.eth.wait_for_transaction_receipt(tx_hash)
print("Contract deployed at:", receipt.contractAddress)

# Append to .env / Update .env for user convenience or next run
try:
    with open(".env", "a") as f:
        f.write(f"\nCONTRACT_ADDRESS={receipt.contractAddress}")
    print("Updated .env with new CONTRACT_ADDRESS")
except Exception as e:
    print("Could not update .env:", e)

# Also write to a dedicated file for the running app to pick up immediately
try:
    with open("artifacts/address.txt", "w") as f:
        f.write(receipt.contractAddress)
    print("Updated artifacts/address.txt")
except Exception as e:
    print("Could not update address.txt:", e)
