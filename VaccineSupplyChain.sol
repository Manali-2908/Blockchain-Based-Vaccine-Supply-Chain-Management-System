// SPDX-License-Identifier: MIT
pragma solidity ^0.8.19;

/// @title VaccineSupplyChain - On-chain batch registry, custody transfers, and recall
/// @author
/// @notice Provides minting, transfer, recall, and history for vaccine batches
import "@openzeppelin/contracts/access/AccessControl.sol";

contract VaccineSupplyChain is AccessControl {
    bytes32 public constant MANUFACTURER_ROLE = keccak256("MANUFACTURER_ROLE");
    bytes32 public constant DISTRIBUTOR_ROLE  = keccak256("DISTRIBUTOR_ROLE");
    bytes32 public constant HEALTHCARE_ROLE   = keccak256("HEALTHCARE_ROLE");
    bytes32 public constant REGULATOR_ROLE    = keccak256("REGULATOR_ROLE");

    struct Batch {
        uint256 id;
        string batchNo;
        uint256 quantity;
        address currentOwner;
        bool recalled;
        string recallReason;
        uint256 createdAt;
    }

    struct CustodyLog {
        address from;
        address to;
        string note;
        uint256 timestamp;
    }

    // batchId => Batch
    mapping(uint256 => Batch) private batches;
    // batchId => custody logs (ordered)
    mapping(uint256 => CustodyLog[]) private custodyLogs;
    // track minted batchIds
    mapping(uint256 => bool) private minted;

    // Events
    event BatchMinted(uint256 indexed batchId, string batchNo, uint256 quantity, address indexed owner, uint256 timestamp);
    event BatchTransferred(uint256 indexed batchId, address indexed from, address indexed to, string note, uint256 timestamp);
    event BatchRecalled(uint256 indexed batchId, address indexed by, string reason, uint256 timestamp);

    constructor(address admin) {
        // deployer or specified admin gets DEFAULT_ADMIN_ROLE
        if (admin == address(0)) {
            _setupRole(DEFAULT_ADMIN_ROLE, msg.sender);
        } else {
            _setupRole(DEFAULT_ADMIN_ROLE, admin);
        }
        // by default give admin all roles
        _setupRole(MANUFACTURER_ROLE, msg.sender);
        _setupRole(DISTRIBUTOR_ROLE, msg.sender);
        _setupRole(HEALTHCARE_ROLE, msg.sender);
        _setupRole(REGULATOR_ROLE, msg.sender);
    }

    /// -------------------------
    /// Core functions
    /// -------------------------

    /// @notice Mint/register a new batch on-chain
    /// @dev batchId must be unique (not minted). Owner will be msg.sender.
    function mintBatch(uint256 batchId, string calldata batchNo, uint256 quantity) external {
        require(!minted[batchId], "Batch already minted");
        // allow manufacturer or admin to mint
        require(hasRole(MANUFACTURER_ROLE, msg.sender) || hasRole(DEFAULT_ADMIN_ROLE, msg.sender),
                "Not authorized to mint");

        Batch storage b = batches[batchId];
        b.id = batchId;
        b.batchNo = batchNo;
        b.quantity = quantity;
        b.currentOwner = msg.sender;
        b.recalled = false;
        b.recallReason = "";
        b.createdAt = block.timestamp;

        minted[batchId] = true;

        emit BatchMinted(batchId, batchNo, quantity, msg.sender, block.timestamp);
    }

    /// @notice Transfer a batch on-chain (no note)
    function transferBatch(uint256 batchId, address to) external {
        _transferBatchInternal(batchId, to, "");
    }

    /// @notice Transfer a batch on-chain with note
    function transferBatchWithNote(uint256 batchId, address to, string calldata note) external {
        _transferBatchInternal(batchId, to, note);
    }

    function _transferBatchInternal(uint256 batchId, address to, string memory note) internal {
        require(minted[batchId], "Batch not found");
        Batch storage b = batches[batchId];
        require(!b.recalled, "Batch is recalled");
        require(b.currentOwner == msg.sender || hasRole(DEFAULT_ADMIN_ROLE, msg.sender),
                "Only current owner or admin can transfer");
        require(to != address(0), "Invalid recipient");

        address from = b.currentOwner;
        b.currentOwner = to;

        // append custody log
        custodyLogs[batchId].push(CustodyLog({
            from: from,
            to: to,
            note: note,
            timestamp: block.timestamp
        }));

        emit BatchTransferred(batchId, from, to, note, block.timestamp);
    }

    /// @notice Recall a batch (only regulator or admin)
    function recallBatch(uint256 batchId, string calldata reason) external {
        require(minted[batchId], "Batch not found");
        require(hasRole(REGULATOR_ROLE, msg.sender) || hasRole(DEFAULT_ADMIN_ROLE, msg.sender),
                "Only regulator or admin can recall");

        Batch storage b = batches[batchId];
        require(!b.recalled, "Already recalled");

        b.recalled = true;
        b.recallReason = reason;

        // Optionally add a custody log to mark recall
        custodyLogs[batchId].push(CustodyLog({
            from: b.currentOwner,
            to: address(0),
            note: string(abi.encodePacked("RECALL: ", reason)),
            timestamp: block.timestamp
        }));

        emit BatchRecalled(batchId, msg.sender, reason, block.timestamp);
    }

    /// -------------------------
    /// Read helpers / history
    /// -------------------------

    /// @notice Get main batch info
    /// @return batchNo, quantity, currentOwner, recalled, recallReason, createdAt
    function getBatch(uint256 batchId) external view returns (
        string memory, uint256, address, bool, string memory, uint256
    ) {
        require(minted[batchId], "Batch not found");
        Batch storage b = batches[batchId];
        return (b.batchNo, b.quantity, b.currentOwner, b.recalled, b.recallReason, b.createdAt);
    }

    /// @notice Number of custody log entries for a batch
    function getCustodyLogCount(uint256 batchId) external view returns (uint256) {
        return custodyLogs[batchId].length;
    }

    /// @notice Get a single custody log by index
    function getCustodyLog(uint256 batchId, uint256 index) external view returns (
        address from, address to, string memory note, uint256 timestamp
    ) {
        require(index < custodyLogs[batchId].length, "Index out of bounds");
        CustodyLog storage c = custodyLogs[batchId][index];
        return (c.from, c.to, c.note, c.timestamp);
    }

    /// @notice Returns all custody logs fields as arrays (convenience; use cautiously for large arrays)
    function getCustodyLogs(uint256 batchId) external view returns (
        address[] memory froms, address[] memory tos, string[] memory notes, uint256[] memory timestamps
    ) {
        uint256 len = custodyLogs[batchId].length;
        froms = new address[](len);
        tos = new address[](len);
        notes = new string[](len);
        timestamps = new uint256[](len);

        for (uint256 i = 0; i < len; i++) {
            CustodyLog storage c = custodyLogs[batchId][i];
            froms[i] = c.from;
            tos[i] = c.to;
            notes[i] = c.note;
            timestamps[i] = c.timestamp;
        }
    }

    /// -------------------------
    /// Utility / role helpers
    /// -------------------------

    /// @notice Utility to check if a batch is recalled
    function isRecalled(uint256 batchId) external view returns (bool) {
        require(minted[batchId], "Batch not found");
        return batches[batchId].recalled;
    }

    /// @notice Returns the role constant value (bytes32) for frontends if needed
    function roleHash(string calldata roleName) external pure returns (bytes32) {
        return keccak256(abi.encodePacked(roleName));
    }

    /// @notice Admin helper to grant initial roles in a single transaction (optional)
    function grantInitialRole(bytes32 role, address account) external {
        require(hasRole(DEFAULT_ADMIN_ROLE, msg.sender), "Only admin");
        _grantRole(role, account);
    }

    /// Fallback: allow admin to renounce or revoke roles via AccessControl functions inherited
}
