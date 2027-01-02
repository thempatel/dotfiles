return {
  "FabijanZulj/blame.nvim",
  cmd = "BlameToggle",
  keys = {
    { "<leader>gb", "<cmd>BlameToggle<cr>", desc = "Git Blame" },
  },
  config = function()
    -- The plugin only recognises 40-character SHA-1 hashes and crashes on the
    -- 64-character ones in SHA-256 repos. Shorten them for its parser, then put
    -- the full hashes back.
    local parser = require("blame.porcelain_parser")
    local parse_porcelain = parser.parse_porcelain
    parser.parse_porcelain = function(lines)
      local hashes = {}
      local shortened = vim.tbl_map(function(line)
        local hash = line:match("^%x+")
        if not hash or #hash ~= 64 then
          return line
        end
        table.insert(hashes, hash)
        return hash:sub(1, 40) .. line:sub(65)
      end, lines)

      local parsed = parse_porcelain(shortened)
      for i, hash in ipairs(hashes) do
        parsed[i].hash = hash
      end
      return parsed
    end

    require("blame").setup({
      max_summary_width = 25,
      mappings = {
        commit_info = "i",
        stack_push = "<TAB>",
        stack_pop = "<BS>",
        show_commit = "<CR>",
        close = { "q" },
      },
      date_format = "%r",
      relative_date_if_recent = true,
    })
  end,
}
