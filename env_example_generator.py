import re

# Define input and output files
input_file = ".env"
output_file = ".env.example_gitignore"

# Regular expression to match key-value pairs with inline comments
env_pattern = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:'([^']*)'|\"([^\"]*)\"|([^#]*))?\s*(#.*)?$"
)

with (
    open(input_file, "r", encoding="utf-8") as infile,
    open(output_file, "w", encoding="utf-8") as outfile,
):
    for line in infile:
        stripped_line = line.strip()

        # Preserve full-line comments and empty lines
        if stripped_line.startswith("#") or stripped_line == "":
            outfile.write(line)
        else:
            # Check for key-value pairs with optional inline comments
            match = env_pattern.match(line)
            if match:
                key = match.group(1)
                comment = match.group(5) if match.group(5) else ""
                outfile.write(
                    f"{key}= {comment.strip()}\n"
                )  # Remove value, keep key and comment
            else:
                outfile.write(line)  # Preserve unrecognized lines as-is

print(f"✅ {output_file} file generated successfully!")
