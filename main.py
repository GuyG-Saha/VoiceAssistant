import jwt

if __name__ == "__main__":
    try:
        algorithms = jwt.get_algorithm_by_name('RS256')
        print("RS256 algorithm is available!")
    except Exception as e:
        print(f"RS256 not available: {e}")