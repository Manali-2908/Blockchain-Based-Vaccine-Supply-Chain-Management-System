# Vaccine Supply Chain - Decentralized (CoWIN-like theme)

This project is a full-stack prototype:
- Permissionless front-end interactions via MetaMask + ethers.js
- Smart contract (ERC-721 style) for batch tokens
- Flask backend for user sessions, off-chain records (MySQL/XAMPP)
- IPFS metadata flow
- Single-file HTML templates (CSS & JS inline) as requested

## Quick steps
1. Start XAMPP MySQL.
2. Create DB & tables:
   - Run: `mysql -u root < init_db.sql` (adjust user/password if needed)
3. Install Python requirements:
   - `pip install -r requirements.txt`
4. Start Flask:
   - `python app.py`
   - Open http://127.0.0.1:5000
5. Smart contract (local testing):
   - `npm install`
   - `npx hardhat node`
   - `npx hardhat run --network localhost scripts/deploy.js`
   - Copy deployed address and set in templates where marked `<REPLACE_CONTRACT_ADDRESS>`
6. Use MetaMask connected to Hardhat local network for blockchain actions.

Notes:
- Private keys and production-level security are not included (demo only).
- All frontend CSS and JS are inline in templates (per your request).

## System Architecture & Algorithms

### 1. Consensus Algorithm
This is the backbone of blockchain, ensuring that all participants agree on the validity of transactions. Since your system is permissioned (not public like Bitcoin), commonly used consensus algorithms are:
•	**Practical Byzantine Fault Tolerance (PBFT):** Ensures fast transaction validation among known participants (manufacturers, distributors, healthcare centers). Suitable for enterprise/private blockchain.
•	**Proof of Authority (PoA):** Relies on trusted validators (e.g., regulators or major supply chain stakeholders). Very efficient for supply chains.
project, PBFT or PoA would be most suitable because they provide fast, secure, and low-energy validation compared to Proof of Work (PoW).

### 2. Cryptographic Algorithms
These secure data, verify authenticity, and protect identities.
•	**Hashing (SHA-256 or Keccak-256):** Used to create a unique digital fingerprint for each vaccine batch.
•	**Digital Signatures (ECDSA – Elliptic Curve Digital Signature Algorithm):** Used to verify sender and receiver identities during custody transfer.

### 3. Smart Contract Logic
Smart contracts act like mini-algorithms written on the blockchain. They are not ML/DL algorithms but rule-based codes that automatically execute actions such as:
•	Validating sender/receiver identity.
•	Checking digital signatures.
•	Triggering vaccine recalls.
•	Updating ledger records.
