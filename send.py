from web3 import Web3

# Connect to Ganache CLI
w3 = Web3(Web3.HTTPProvider("http://127.0.0.1:8545"))
if w3.is_connected():
    print("✅ Web3 connected to Ganache CLI")
else:
    print("❌ Failed to connect")

# Get the latest block number
latest_block = w3.eth.block_number
print(f"Latest block number: {latest_block}\n")

# Loop through all blocks
for block_num in range(1, latest_block + 1):  # Skip block 0 (genesis)
    block = w3.eth.get_block(block_num, full_transactions=True)
    print(f"=== Block {block_num} ===")
    
    if not block.transactions:
        print("No transactions in this block.\n")
        continue

    # Print all transactions in the block
    for tx in block.transactions:
        receipt = w3.eth.get_transaction_receipt(tx.hash)
        print(f"Tx Hash   : {tx.hash.hex()}")
        print(f"From      : {tx['from']}")
        print(f"To        : {tx['to']}")
        print(f"Gas used  : {receipt['gasUsed']}")
        print(f"Block     : {receipt['blockNumber']}")
        print(f"Status    : {receipt['status']}")
        print("-" * 40)

print("\n✅ All transactions listed!")
