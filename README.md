# ME-RANDOMU / 目ランダム

**Experimental cryptographic key derivation using Earth-observation imagery and operating-system entropy.**

ME-RANDOMU is an experimental Python project that explores the use of public Earth-observation imagery as an additional input for cryptographic key derivation.

The project combines image-derived data with operating-system randomness to construct key material, then uses **ChaCha20-Poly1305** for authenticated encryption.

## Features

- Earth-observation imagery collection.
- Image data extraction and processing.
- Operating-system entropy integration.
- Experimental cryptographic key derivation.
- ChaCha20-Poly1305 authenticated encryption.
- Authenticated decryption and integrity verification.

## Cryptography

ME-RANDOMU uses:

- **ChaCha20-Poly1305:** Authenticated encryption with associated data (AEAD).
- **OS entropy:** Randomness obtained from the operating system's cryptographically secure random number generator.
- **Image-derived input:** Data extracted from collected Earth-observation imagery.

Image-derived data is treated as supplementary input, not as a proven source of cryptographic entropy. The security of the system must not depend on assumptions about image unpredictability.

## Project Structure

```text
RANDOMUME/
├── main.py
├── decrypt.py
└── README.md
```

*The project structure is subject to change during development.*

## Installation

Clone the repository:

```bash
git clone https://github.com/USERNAME/RANDOMUME.git
cd RANDOMUME
```

## Usage

```bash
python3 main.py
```

## Project Status

**Experimental / Under Development**

ME-RANDOMU is a research-oriented project intended to explore entropy processing, cryptographic key derivation, and authenticated encryption.

It has not been independently audited or demonstrated to provide security beyond established cryptographic implementations.

**Do not use it to protect sensitive data or as a replacement for established key-generation systems.**
