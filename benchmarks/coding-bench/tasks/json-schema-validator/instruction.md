Repair validator.py in /workspace using only the Python standard library.
Implement validate(data, schema) returning sorted unique failing paths ($ at root, $.key.0 for array items). Support type object/array/string/integer/number/boolean/null, required keys, optional properties and items. Ignore unknown keys. Stop at type mismatch. Booleans are not numbers.
