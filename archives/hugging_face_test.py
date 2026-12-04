from datasets import load_dataset
import pandas as pd
ds = load_dataset("siddharthmb/stocks-earnings-eps_estimate", )
df = pd.DataFrame(ds)
print(df.columns)